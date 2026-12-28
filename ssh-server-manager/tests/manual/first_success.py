"""Measure an actual install → first SSH check against disposable, pinned loopback hosts.

Run with the project's test Python. The optional wheel is installed with its own
dependencies in a fresh venv. No user SSH configuration, passwords, keychain
entries, browser launch URLs or command output are stored in the report.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
import json
import logging
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import venv

from modern_fixture import LoopbackSSH, paramiko, private_ssh_fixture_file, quote_value


PROJECT = Path(__file__).resolve().parents[2]
SCENARIOS = {
    "personal": ("home", "backup"),
    "cluster": ("gpu01", "gpu02"),
    "production": ("bastion", "prod-db"),
}


class Run:
    """Each stage emits only an allowlisted name, elapsed time and outcome."""

    def __init__(self, root: Path, wheel: Path | None):
        self.root = root
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("SSH_", "SSM_", "HOPLOOM_", "PYTHON", "GIT_", "DSH_"))}
        self.env.update(SSM_DATA_DIR=str(root / "data"), SSM_RUNTIME_DIR=str(root / "runtime"),
                        SSM_ORIGINAL_SSH_CONFIG=str(root / "original.conf"),
                        SSM_MANAGED_SSH_CONFIG=str(root / "managed.conf"),
                        HOME=str(root), USERPROFILE=str(root), PYTHONUTF8="1")
        self.command = [sys.executable, str(PROJECT / "scripts" / "hoploom.py")]
        self.report = {"os": platform.system(), "python": platform.python_version(),
                       "install": "wheel" if wheel else "source", "hosts": sum(map(len, SCENARIOS.values())),
                       "stages": [], "ok": False}
        self.stage = "setup"
        self.started = time.perf_counter()
        self.wheel = wheel

    def done(self, outcome: str = "ok"):
        self.report["stages"].append({"name": self.stage, "outcome": outcome,
                                      "ms": round((time.perf_counter() - self.started) * 1000, 1)})

    def require(self, condition):
        if not condition:
            raise RuntimeError(self.stage)

    def install(self):
        if not self.wheel:
            return
        self.stage = "install"
        self.started = time.perf_counter()
        environment = self.root / "venv"
        venv.EnvBuilder(with_pip=True).create(environment)
        scripts = environment / ("Scripts" if os.name == "nt" else "bin")
        python = scripts / ("python.exe" if os.name == "nt" else "python")
        result = subprocess.run([str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check",
                                 str(self.wheel)], cwd=self.root, capture_output=True, timeout=240,
                                stdin=subprocess.DEVNULL, env=self.env)
        self.require(result.returncode == 0)
        self.command = [str(scripts / ("hoploom.exe" if os.name == "nt" else "hoploom"))]
        self.done()

    def cli(self, stage, *args, code=0, error=None):
        self.stage = stage
        self.started = time.perf_counter()
        result = subprocess.run([*self.command, *args, "--json"], cwd=self.root, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=35)
        if result.returncode != code:
            # Report only fixed diagnostic categories. Output may contain paths,
            # host identifiers or client diagnostics and must stay private.
            output = (result.stdout + result.stderr).lower()
            markers = ("ssh-failed", "authentication-failed", "host-key-untrusted", "timeout",
                       "open user config", "configuration file", "connection closed", "resolve hostname",
                       "not found", "no such file", "permission denied", "invalid", "not recognized")
            self.report.update(exit_code=result.returncode, markers=[m for m in markers if m.encode() in output])
        self.require(result.returncode == code)
        data = json.loads(result.stdout)
        if error:
            self.require(data.get("error_code") == error)
        self.done(error or "ok")
        return data

    def exercise(self):
        selected = os.environ.get("SSM_TEST_SSH_CLIENT")
        if selected:
            self.stage = "select_client"
            self.env["PATH"] = str(Path(selected).parent) + os.pathsep + self.env["PATH"]
            self.require(Path(shutil.which("ssh", path=self.env["PATH"])).samefile(selected))
        self.install()
        doctor = self.cli("doctor", "doctor")
        self.require(doctor["ok"])
        self.report["version"] = doctor["version"]["hoploom"]
        self.require(self.cli("empty", "server", "list") == [])
        remote = self.root / "remote"
        remote.mkdir()
        (remote / "existing.txt").write_bytes(b"loopback fixture\n")
        key = paramiko.RSAKey.generate(2048)
        identity = self.root / "fixture-key"
        key.write_private_key_file(str(identity))
        private_ssh_fixture_file(identity)
        with ExitStack() as stack:
            servers = {}
            original = self.root / "original.conf"
            known = self.root / "known_hosts"
            config = []
            for names in SCENARIOS.values():
                for alias in names:
                    server = LoopbackSSH(remote, key)
                    stack.callback(server.close)
                    servers[alias] = server
                    config.append(f"Host {alias}\n HostName 127.0.0.1\n User fixture\n Port {server.port}\n")
                    if alias == "prod-db":
                        config.append(" ProxyJump bastion\n")
                        servers["bastion"].allowed_ports.add(server.port)
            config.append(f"Host *\n UserKnownHostsFile {quote_value(str(known))}\n"
                          " GlobalKnownHostsFile none\n StrictHostKeyChecking yes\n UpdateHostKeys no\n"
                          " IdentityAgent none\n IdentitiesOnly yes\n ForwardAgent no\n AddKeysToAgent no\n")
            original.write_text("".join(config), encoding="utf-8")
            known.write_text("".join(f"[127.0.0.1]:{s.port} {s.host_key.get_name()} {s.host_key.get_base64()}\n"
                                     for s in servers.values()), encoding="utf-8")
            for path in (original, known):
                private_ssh_fixture_file(path)
            preview = self.cli("preview", "server", "import")
            self.require(not preview["errors"] and {row["server"]["alias"] for row in preview["items"]
                                                    if row["action"] == "add"} == servers.keys())
            self.require(self.cli("preview_read_only", "server", "list") == [])
            applied = self.cli("apply", "server", "import", "--apply")
            self.require(not applied["errors"] and set(applied["added"]) == servers.keys())
            credential = self.cli("save_key", "credential", "add-key", "lab", "--key-path", str(identity))
            self.require(credential["kind"] == "key")
            for scenario, names in SCENARIOS.items():
                for alias in names:
                    tags = ["--tag", "gpu"] if scenario == "cluster" else []
                    host = self.cli("bind_" + alias, "server", "edit", alias, "--credential", "lab", *tags)
                    self.require(host["credential_id"] == credential["id"])
                    if alias == "home":
                        self.require(all(not item.auth_attempts for item in servers.values()))
                    if alias == "prod-db":
                        self.require(host["proxy_jumps"] == ["bastion"])
                    try:
                        result = self.cli("check_" + alias, "server", "test", alias)
                    finally:
                        if alias == "prod-db":
                            self.report.update(jump_forwards=servers["bastion"].forward_attempts,
                                               target_auth=servers[alias].auth_attempts)
                    self.require(result["ok"] and servers[alias].auth_attempts > 0)
                    if alias == "home":
                        self.report["first_success_ms"] = round(sum(row["ms"] for row in self.report["stages"]), 1)
                if scenario == "production":
                    self.require(servers["bastion"].forward_attempts > 0)
            self.require(not any(s.rejected_commands for s in servers.values()))
            copy = self.root / "copy.txt"
            self.cli("download", "get", "home:/existing.txt", str(copy))
            self.require(copy.read_bytes() == (remote / "existing.txt").read_bytes())
            self.cli("upload", "put", str(copy), "home:/uploaded.txt")
            self.require((remote / "uploaded.txt").read_bytes() == copy.read_bytes())
            # The host key comes only from the disposable server, never the network.
            pins = known.read_bytes()
            known.write_bytes(b"")
            self.cli("missing_pin", "server", "test", "home", code=1, error="host-key-untrusted")
            known.write_bytes(pins)
            self.require(self.cli("restored_pin", "server", "test", "home")["ok"])
            # A changed username must be previewed and skipped without explicit overwrite.
            original.write_text("".join(config).replace(" User fixture\n", " User changed\n", 1), encoding="utf-8")
            conflicts = self.cli("conflict", "server", "import")
            self.require([item["server"]["alias"] for item in conflicts["items"]
                          if item["action"] == "conflict"] == ["home"])
            self.require(self.cli("preserve", "server", "import", "--apply")["skipped"] == ["home"])
            self.require(self.cli("unchanged", "server", "show", "home")["username"] == "fixture")
            previous = self.env["PATH"]
            self.env["PATH"] = str(self.root / "missing-tools")
            try:
                failed = self.cli("missing_tools", "doctor", code=1)
                self.require(not failed["ssh"]["ok"] and failed["ssh"]["dependency_plan"][:3]
                             == ["hoploom", "deps", "plan"])
            finally:
                self.env["PATH"] = previous
            self.require(self.cli("restored_tools", "doctor")["ok"])
            self.report["ok"] = True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, help="install this local wheel into a disposable venv")
    args = parser.parse_args()
    if args.wheel and (not args.wheel.is_file() or args.wheel.suffix != ".whl"):
        parser.error("expected an existing .whl file")
    logging.getLogger("paramiko").setLevel(logging.CRITICAL)
    with tempfile.TemporaryDirectory(prefix="hl-first-", dir="/tmp" if os.name != "nt" else None) as directory:
        run = Run(Path(directory), args.wheel.resolve() if args.wheel else None)
        try:
            run.exercise()
        except Exception as exc:
            # Never echo output, argv, or exceptions that may include local identifiers.
            run.report.update(failed_stage=run.stage, reason=type(exc).__name__)
        print(json.dumps(run.report, indent=2))
        return 0 if run.report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
