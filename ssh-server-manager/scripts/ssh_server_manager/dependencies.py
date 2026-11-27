"""Plan and repair Hoploom's local dependencies without opening app state.

This module deliberately uses only the Python standard library. It is the
recovery entry point when importing the full CLI is not possible yet.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

from . import __version__


FEATURES = ("core", "mount", "mosh", "geoip")
CORE_MODULES = (
    "fastapi",
    "uvicorn",
    "webauthn",
    "argon2",
    "cryptography",
    "keyring",
    "platformdirs",
    "pydantic",
    "multipart",
    "yaml",
)

_PROBE = r'''
import importlib, json, sys

runtime_usable = sys.version_info >= (3, 10)
for builtin in ("sqlite3", "ssl"):
    try:
        importlib.import_module(builtin)
    except Exception:
        runtime_usable = False
missing = []
for name in sys.argv[1:]:
    try:
        importlib.import_module(name)
    except Exception:
        missing.append(name)
print(json.dumps({
    "runtime_usable": runtime_usable,
    "missing_modules": missing,
    "prefix": sys.prefix,
    "base_prefix": sys.base_prefix,
}))
'''


def source_root() -> Path | None:
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").is_file() else None


def environment_python() -> Path:
    root = source_root()
    if root is not None:
        return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return Path(sys.executable).resolve()


def _is_root() -> bool:
    return os.name != "nt" and os.geteuid() == 0


def _distribution() -> dict[str, str]:
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        return {}
    return {key: release[key] for key in ("ID", "ID_LIKE", "VERSION_ID") if key in release}


def run_installer(
    argv: Sequence[str],
    *,
    timeout: int = 600,
    capture_output: bool = True,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run one owned installer process tree without invoking a shell."""
    command = [str(part) for part in argv]
    if capture_output:
        kwargs.setdefault("stdout", subprocess.PIPE)
        kwargs.setdefault("stderr", subprocess.PIPE)
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    if os.name == "nt":
        kwargs.setdefault("creationflags", subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs.setdefault("start_new_session", True)
    process = subprocess.Popen(command, **kwargs)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def probe_python(python: Path, modules: Sequence[str] = CORE_MODULES) -> dict[str, Any]:
    """Probe imports and, when possible, package consistency in one interpreter."""
    if not python.is_file():
        return {
            "ok": False,
            "runtime_usable": False,
            "python": str(python),
            "missing_modules": list(modules),
            "dependency_check": "not_run",
            "message": "The selected Python interpreter does not exist.",
        }
    try:
        result = subprocess.run(
            [str(python), "-I", "-c", _PROBE, *modules],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        payload = json.loads(result.stdout) if result.returncode == 0 else None
        if not isinstance(payload, dict):
            raise ValueError("invalid probe response")
        missing = payload.get("missing_modules")
        if not isinstance(missing, list) or not all(isinstance(item, str) for item in missing):
            raise ValueError("invalid probe response")
        runtime_usable = bool(payload.get("runtime_usable"))
    except (OSError, subprocess.TimeoutExpired, ValueError, json.JSONDecodeError):
        return {
            "ok": False,
            "runtime_usable": False,
            "python": str(python),
            "missing_modules": list(modules),
            "dependency_check": "not_run",
            "message": "The selected Python environment cannot run the dependency probe.",
        }

    dependency_check = "not_run"
    if runtime_usable and not missing:
        uv = shutil.which("uv")
        check_argv = (
            [uv, "pip", "check", "--no-config", "--python", str(python)]
            if uv
            else [str(python), "-I", "-m", "pip", "check"]
        )
        try:
            checked = subprocess.run(
                check_argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                check=False,
            )
            if checked.returncode == 0:
                dependency_check = "passed"
            elif not uv and "No module named pip" in (checked.stderr or ""):
                dependency_check = "unavailable"
            else:
                dependency_check = "failed"
        except (OSError, subprocess.TimeoutExpired):
            dependency_check = "unavailable"

    return {
        "ok": runtime_usable and not missing and dependency_check != "failed",
        "runtime_usable": runtime_usable,
        "python": str(python),
        "missing_modules": missing,
        "dependency_check": dependency_check,
        "venv": payload.get("prefix") != payload.get("base_prefix"),
    }


def _step(
    message: str,
    *,
    argv: Sequence[str] | None = None,
    automatic: bool = False,
    scope: str | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "automatic": automatic,
        "argv": [str(item) for item in argv] if argv else None,
        "message": message,
    }
    if scope:
        result["scope"] = scope
    if url:
        result["url"] = url
    return result


def _linux_package_manager() -> tuple[str, str] | None:
    distro = _distribution()
    family = set((distro.get("ID", "") + " " + distro.get("ID_LIKE", "")).split())
    if family & {"debian", "ubuntu"} and shutil.which("apt-get"):
        return "apt-get", "debian"
    if family & {"fedora", "rhel", "centos", "almalinux", "rocky"} and shutil.which("dnf"):
        return "dnf", "fedora"
    return None


def _native_step(feature: str, system: str) -> dict[str, Any]:
    packages = {
        "Darwin": {
            "core": ["openssh"],
            "mosh": ["mosh"],
            "mount": ["gromgit/fuse/sshfs-mac"],
        },
    }
    if system == "Darwin":
        brew = shutil.which("brew")
        if not brew:
            return _step("Install Homebrew, then rerun the dependency plan.", url="https://brew.sh")
        return _step(
            "Install the selected Homebrew package without auto-updating or sudo.",
            argv=[brew, "install", *packages[system][feature]],
            automatic=True,
            scope="user-packages",
        )
    if system == "Linux":
        selected = _linux_package_manager()
        if not selected:
            return _step("Install the feature with the package manager for this Linux distribution.")
        manager, family = selected
        package = {
            "debian": {"core": "openssh-client", "mosh": "mosh", "mount": "sshfs"},
            "fedora": {"core": "openssh-clients", "mosh": "mosh", "mount": "fuse-sshfs"},
        }[family][feature]
        command: list[str] = [manager, "install", "-y", package]
        if not _is_root():
            sudo = shutil.which("sudo")
            if not sudo:
                return _step(
                    f"An administrator must run: {' '.join(command)}",
                    argv=command,
                )
            command = [sudo, "-n", *command]
        return _step(
            "Install the selected distribution package without waiting for a password prompt.",
            argv=command,
            automatic=True,
            scope="system-packages",
        )
    if system == "Windows":
        if feature == "core" and shutil.which("winget"):
            return _step(
                "Enable the Windows OpenSSH client with winget; Windows may request administrator approval.",
                argv=[
                    shutil.which("winget"),
                    "install",
                    "--id",
                    "Microsoft.OpenSSH.Beta",
                    "--exact",
                    "--accept-source-agreements",
                    "--accept-package-agreements",
                ],
                automatic=True,
                scope="system-packages",
            )
        if feature == "core":
            return _step("Enable the Windows OpenSSH Client optional feature, then reopen the terminal.")
        if feature == "mount":
            return _step(
                "Install WinFsp and SSHFS-Win, completing their administrator/driver dialogs, then reopen the terminal.",
                argv=["winget", "install", "SSHFS-Win.SSHFS-Win"],
                url="https://github.com/winfsp/sshfs-win",
            )
    return _step("No supported automatic package recipe is available for this platform.")


def _python_step(probe: dict[str, Any]) -> dict[str, Any]:
    root = source_root()
    if root is not None:
        bootstrap = root / "scripts" / "bootstrap.py"
        environment = root / ".venv"
        if environment.exists() and (not environment.is_dir() or not environment_python().is_file() or not probe.get("runtime_usable")):
            return _step(
                "Preserve the broken .venv, then bootstrap a replacement with --rebuild and recheck it.",
                argv=[sys.executable, str(bootstrap), "--rebuild"],
                automatic=True,
                scope="project-venv",
            )
        return _step(
            "Create or repair this source checkout's isolated .venv and install runtime dependencies.",
            argv=[sys.executable, str(bootstrap)],
            automatic=True,
            scope="project-venv",
        )

    python = environment_python()
    if probe.get("venv") and shutil.which("uv"):
        return _step(
            "Install the current Hoploom version into its existing isolated environment with uv.",
            argv=[shutil.which("uv"), "pip", "install", "--no-config", "--python", str(python), f"hoploom=={__version__}"],
            automatic=True,
            scope="venv",
        )
    if probe.get("venv"):
        return _step(
            "Install the current Hoploom version into its existing isolated environment with pip.",
            argv=[str(python), "-m", "pip", "install", f"hoploom=={__version__}"],
            automatic=True,
            scope="venv",
        )
    return _step(
        "Repair this installation through its owner (pipx, uv, Homebrew or the system package manager); global Python is not modified.",
    )


def _python_extra_step(package: str) -> dict[str, Any]:
    """Install one optional Python package without changing a global interpreter."""
    root = source_root()
    if root is not None:
        python = environment_python()
        if not python.is_file():
            return _step("Prepare the source checkout's .venv first, then install the optional Python package.")
        uv = shutil.which("uv")
        if uv:
            return _step(
                "Install the optional reader into the source checkout's isolated environment.",
                argv=[uv, "pip", "install", "--no-config", "--python", str(python), package],
                automatic=True,
                scope="venv",
            )
        return _step(
            "Install the optional reader into the source checkout's isolated environment.",
            argv=[str(python), "-m", "pip", "install", package],
            automatic=True,
            scope="venv",
        )
    python = environment_python()
    if sys.prefix != sys.base_prefix:
        uv = shutil.which("uv")
        if uv:
            return _step(
                "Install the optional reader into Hoploom's isolated environment.",
                argv=[uv, "pip", "install", "--no-config", "--python", str(python), package],
                automatic=True,
                scope="venv",
            )
        return _step(
            "Install the optional reader into Hoploom's isolated environment.",
            argv=[str(python), "-m", "pip", "install", package],
            automatic=True,
            scope="venv",
        )
    return _step("Install this optional Python package through the owner of the current installation; global Python is not modified.")


def _capability(feature: str) -> dict[str, Any]:
    try:
        if feature == "mount":
            from .mounts import mount_capability

            return mount_capability()
        if feature == "mosh":
            from .mosh import mosh_capability

            return mosh_capability()
        from .geoip import capability

        return capability()
    except ImportError:
        return {
            "ok": False,
            "needs_core": True,
            "message": "Core Hoploom dependencies must be restored before probing this feature.",
        }


def _core_plan(system: str) -> dict[str, Any]:
    python = environment_python()
    probe = probe_python(python)
    tools = {name: shutil.which(name) for name in ("ssh", "sftp", "ssh-keygen")}
    steps: list[dict[str, Any]] = []
    if not probe["ok"]:
        steps.append(_python_step(probe))
    if not all(tools.values()):
        steps.append(_native_step("core", system))
    notes = ["Run hoploom doctor after dependency repair to check the vault and local storage."]
    if probe.get("dependency_check") == "unavailable":
        notes.append("Package compatibility could not be checked; imports and the Python runtime were checked.")
    return {
        "feature": "core",
        "required": True,
        "status": "ready" if not steps else "installable" if all(step["automatic"] for step in steps) else "needs_attention",
        "capability": {"python": probe, "tools": tools, "ok": probe["ok"] and all(tools.values())},
        "steps": steps,
        "notes": notes,
    }


def _feature_plan(feature: str, system: str) -> dict[str, Any]:
    if feature == "core":
        return _core_plan(system)
    if feature == "mosh" and system == "Windows":
        return {
            "feature": feature,
            "required": False,
            "status": "unsupported",
            "capability": {"ok": False},
            "steps": [],
            "notes": ["Hoploom does not support mosh on Windows; use ordinary connect instead."],
        }

    capability = _capability(feature)
    steps: list[dict[str, Any]] = []
    notes: list[str] = []
    if not capability.get("ok"):
        if capability.get("needs_core"):
            steps.append(_step(capability["message"]))
        elif feature == "mosh":
            steps.append(_native_step(feature, system))
            notes.append("The host still needs mosh-server and UDP connectivity; this command changes only the local client.")
        elif feature == "mount" and system == "Darwin":
            try:
                from .mounts import _macfuse_installed

                macfuse = _macfuse_installed()
            except ImportError:
                macfuse = False
            if not macfuse:
                steps.append(_step(
                    "Install and approve macFUSE in macOS system settings, then rerun the plan.",
                    argv=["brew", "install", "--cask", "macfuse"],
                    url="https://macfuse.io",
                ))
            else:
                steps.append(_native_step(feature, system))
            notes.append("Mount detection does not mount anything and cannot approve a kernel/system extension.")
        elif feature == "mount":
            steps.append(_native_step(feature, system))
            notes.append("Mount detection does not mount anything or verify that a driver is active.")
        elif capability.get("backend") == "mmdb":
            # The reader is the only installable part; the database remains user-supplied.
            steps.append(_python_extra_step("geoip2"))
        else:
            steps.append(_step(
                "Provide a local CIDR CSV or licensed MMDB; a Python package cannot supply the GeoIP data.",
            ))
    return {
        "feature": feature,
        "required": False,
        "status": "ready" if capability.get("ok") else "installable" if steps and all(step["automatic"] for step in steps) else "needs_attention",
        "capability": capability,
        "steps": steps,
        "notes": notes,
    }


def plan_dependencies(features: Sequence[str] | None = None) -> dict[str, Any]:
    selected = list(dict.fromkeys(features or ("core",)))
    unknown = [feature for feature in selected if feature not in FEATURES]
    if unknown:
        raise ValueError(f"Unknown dependency feature: {unknown[0]}")
    system = platform.system()
    items = [_feature_plan(feature, system) for feature in selected]
    return {
        "ok": True,
        "action": "plan",
        "platform": system,
        "architecture": platform.machine(),
        "distribution": _distribution() if system == "Linux" else {},
        "features": selected,
        "ready": all(item["status"] == "ready" for item in items),
        "items": items,
    }


def _error_code(stderr: str) -> str:
    lowered = stderr.casefold()
    if any(marker in lowered for marker in ("password is required", "a terminal is required", "not in the sudoers")):
        return "needs_privilege"
    return "install_failed"


def install_dependencies(features: Sequence[str] | None = None, *, timeout: int = 600) -> dict[str, Any]:
    if timeout < 1 or timeout > 1800:
        raise ValueError("dependency install timeout must be between 1 and 1800 seconds")
    initial = plan_dependencies(features)
    results: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    environment = {
        **os.environ,
        "PIP_NO_INPUT": "1",
        "UV_NO_PROGRESS": "1",
        "HOMEBREW_NO_AUTO_UPDATE": "1",
        "HOMEBREW_NO_SUDO": "1",
        "DEBIAN_FRONTEND": "noninteractive",
    }
    for item in initial["items"]:
        for step in item["steps"]:
            if not step["automatic"]:
                break
            argv = step.get("argv")
            if not argv:
                continue
            step_environment = environment
            if step.get("scope") == "project-venv":
                step_environment = {
                    **environment,
                    "HOPLOOM_BOOTSTRAP_WRAPPED": "1",
                    "HOPLOOM_INSTALL_TIMEOUT": str(timeout),
                }
            entry: dict[str, Any] = {"feature": item["feature"], "argv": argv}
            try:
                completed = run_installer(
                    argv,
                    timeout=timeout,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=step_environment,
                )
                entry["returncode"] = completed.returncode
                if completed.returncode:
                    errors[item["feature"]] = _error_code(completed.stderr or "")
            except subprocess.TimeoutExpired:
                errors[item["feature"]] = "timeout"
            except OSError:
                errors[item["feature"]] = "command_unavailable"
            if item["feature"] in errors:
                entry["error_code"] = errors[item["feature"]]
            results.append(entry)
            if item["feature"] in errors:
                break

    after = plan_dependencies(initial["features"])
    messages = {
        "needs_privilege": "Administrator authorization is required. Complete it in a terminal, then rerun the plan.",
        "timeout": "The installer timed out; inspect detection before retrying.",
        "command_unavailable": "The planned installer is unavailable; check PATH and the package manager.",
        "install_failed": "The installer failed; check its configured repositories, network and environment.",
    }
    for item in after["items"]:
        feature = item["feature"]
        if feature in errors:
            item["status"] = "needs_attention" if errors[feature] == "needs_privilege" else "failed"
            item["error_code"] = errors[feature]
            item["message"] = messages[errors[feature]]
        elif item["status"] == "installable":
            item["status"] = "needs_attention"
            item["message"] = "Installation ran, but the feature is still unavailable after recheck."
    after.update(action="install", results=results)
    after["ready"] = after["ok"] = all(item["status"] == "ready" for item in after["items"])
    return after


def configure_parser(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="deps_action", required=True)
    for action in ("plan", "install"):
        command = actions.add_parser(action, help="inspect local dependencies" if action == "plan" else "install selected local dependencies and recheck")
        command.add_argument("--feature", action="append", choices=FEATURES, help="repeat to select features; default: core")
        command.add_argument("--json", action="store_true", help="emit machine-readable JSON")
        if action == "install":
            command.add_argument("--timeout", type=int, default=600, help="seconds per installer command, 1-1800")


def run(args: argparse.Namespace) -> dict[str, Any]:
    if args.deps_action == "plan":
        return plan_dependencies(args.feature)
    return install_dependencies(args.feature, timeout=args.timeout)


def emit_report(report: dict[str, Any], *, as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return
    for item in report["items"]:
        print(f"{item['feature']}: {item['status']}")
        for step in item["steps"]:
            kind = "install" if step["automatic"] else "manual"
            print(f"  {kind}: {step['message']}")
            if step.get("argv"):
                print(f"    command: {json.dumps(step['argv'], ensure_ascii=False)}")
        for note in item.get("notes", []):
            print(f"  note: {note}")
        if item.get("error_code"):
            print(f"  error: {item['error_code']}")
        if item.get("message"):
            print(f"  {item['message']}")
    print(f"ready={report['ready']}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    configure_parser(parser)
    args = parser.parse_args(argv)
    try:
        report = run(args)
    except ValueError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": "ValueError", "message": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
    emit_report(report, as_json=args.json)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
