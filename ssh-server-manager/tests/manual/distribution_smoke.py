"""Check the local Skill installer and pipx with only disposable profiles and links.

Needs Git, a Rust toolchain, pipx, Python 3.10+ and the matching locally built wheel.
Run in a checkout. On Linux provide a desktop secret service (or dbus-run-session).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[3]
WINDOWS = os.name == "nt"


def exercise(root: Path, wheel: Path) -> None:
    checkout = root / "source"
    # Copy the public file set only. Never reuse a checkout venv or real user links.
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", "ssh-server-manager",
                                     "install.sh", "install.ps1"], cwd=ROOT)
    for path in paths.split(b"\0"):
        if not path:
            continue
        relative = Path(os.fsdecode(path))
        target = checkout / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / relative, target)
    home = root / "home"
    skills = home / ".codex" / "skills"
    skills.mkdir(parents=True)
    bin_dir = root / "pipx-bin"
    app_data = home / "AppData" / "Local"
    app_data.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ("SSM_", "HOPLOOM_", "PYTHON", "GIT_", "SSH_", "PIPX_", "DSH_"))}
    env.pop("VIRTUAL_ENV", None)
    env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(app_data), APPDATA=str(app_data),
               CARGO_HOME=env.get("CARGO_HOME", str(Path.home() / ".cargo")),
               RUSTUP_HOME=env.get("RUSTUP_HOME", str(Path.home() / ".rustup")),
               SSM_DATA_DIR=str(root / "data"), SSM_RUNTIME_DIR=str(root / "runtime"),
               SSM_MANAGED_SSH_CONFIG=str(root / "managed.conf"), SSM_ORIGINAL_SSH_CONFIG=str(root / "original"),
               PIPX_HOME=str(root / "pipx"), PIPX_BIN_DIR=str(bin_dir), PIPX_MAN_DIR=str(root / "man"),
               PIPX_DEFAULT_PYTHON=sys.executable, PYTHONUTF8="1")
    env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), str(bin_dir), env["PATH"]])

    def step(stage, *command):
        print("stage", stage, flush=True)
        result = subprocess.run(command, cwd=checkout, env=env, capture_output=True, timeout=600,
                                stdin=subprocess.DEVNULL)
        if result.returncode:
            raise RuntimeError(stage)
        return result.stdout

    installer = (["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                  "-File", "install.ps1"] if WINDOWS else ["sh", "./install.sh"])
    installed = step("install-script", *installer)
    if not all(item in installed for item in (b"hoploom doctor", b"quickstart.md", b"hoploom ui", b"cookies")):
        raise RuntimeError("installer handoff")
    if (skills / "hoploom").resolve() != (checkout / "ssh-server-manager").resolve():
        raise RuntimeError("Skill link")
    links = app_data / "hoploom" / "bin" if WINDOWS else home / ".local" / "bin"
    for name in ("hoploom", "serverctl"):
        command = links / (name + (".cmd" if WINDOWS else ""))
        if not json.loads(step("linked-" + name, command, "doctor", "--json"))["ok"]:
            raise RuntimeError("linked doctor")
    pipx = shutil.which("pipx", path=env["PATH"])
    if not pipx:
        raise RuntimeError("pipx is missing")
    cli = bin_dir / ("hoploom.exe" if WINDOWS else "hoploom")
    legacy = bin_dir / ("serverctl.exe" if WINDOWS else "serverctl")
    step("pipx-install", pipx, "install", str(wheel))
    if not json.loads(step("pipx-doctor", cli, "doctor", "--json"))["ok"]:
        raise RuntimeError("pipx doctor")
    step("create-profile", cli, "server", "add", "sample", "--hostname", "example.invalid",
         "--username", "fixture", "--json")
    step("pipx-uninstall", pipx, "uninstall", "hoploom")
    if any(os.path.lexists(path) for path in (cli, legacy)):
        raise RuntimeError("launcher left behind")
    step("pipx-reinstall", pipx, "install", str(wheel))
    if json.loads(step("legacy-read", legacy, "server", "show", "sample", "--json"))["alias"] != "sample":
        raise RuntimeError("profile not preserved")
    step("pipx-cleanup", pipx, "uninstall", "hoploom")
    print("Success")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    args = parser.parse_args()
    if not args.wheel.is_file() or args.wheel.suffix != ".whl":
        parser.error("supply a local wheel")
    with tempfile.TemporaryDirectory(prefix="hl-dist-", dir=None if WINDOWS else "/tmp") as directory:
        try:
            exercise(Path(directory), args.wheel.resolve())
        except Exception as exc:
            print("Distribution check failed at the last stage", type(exc).__name__)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
