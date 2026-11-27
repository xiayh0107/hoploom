"""On-demand isolated Python virtual environments for Tier B plugins.

Heavy third-party dependencies (pyarrow, pypdf, openpyxl, etc.) never touch
Hoploom's core virtualenv or the user's global Python interpreter. Each plugin
gets a deterministic environment directory under ``<SSM_DATA_DIR>/plugins/envs/``
keyed by ``<plugin_key>-<deps_sha256[:12]>``.

Creation prefers ``uv venv`` + ``uv pip install`` and falls back to the stdlib
``venv`` + ``pip`` toolchain when ``uv`` is unavailable. Offline or failed
installations return a structured ``needs_attention`` report rather than mutating
Hoploom's core installation.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Sequence

from .dependencies import probe_python, run_installer
from .paths import ensure_private_dir, plugin_envs_dir
from .plugin_manifest import PluginDependencyError


def deps_fingerprint(dependencies: Sequence[str]) -> str:
    """Stable hash of the declared dependency list and Python minor version."""
    normalized = sorted(str(item).strip() for item in dependencies if str(item).strip())
    py_tag = f"py{sys.version_info.major}.{sys.version_info.minor}"
    payload = "\n".join([py_tag, *normalized]).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _venv_python(env_dir: Path) -> Path:
    return env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _safe_slug(plugin_key: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "_" for ch in plugin_key)


class PluginEnvManager:
    """Plan, probe, and prepare isolated virtualenvs for Tier B plugins."""

    def __init__(self, envs_root: Path | None = None) -> None:
        self._envs_root = envs_root

    @property
    def envs_root(self) -> Path:
        if self._envs_root is not None:
            return ensure_private_dir(self._envs_root)
        return plugin_envs_dir()

    def env_dir(self, plugin_key: str, dependencies: Sequence[str]) -> Path | None:
        deps = [str(item).strip() for item in dependencies if str(item).strip()]
        if not deps:
            return None
        digest = deps_fingerprint(deps)[:12]
        return self.envs_root / f"{_safe_slug(plugin_key)}-{digest}"

    def python_for(self, plugin_key: str, dependencies: Sequence[str]) -> Path:
        """Return the isolated venv Python when deps are declared, else current Python."""
        target = self.env_dir(plugin_key, dependencies)
        if target is None:
            return Path(sys.executable).resolve()
        return _venv_python(target)

    def probe(
        self,
        plugin_key: str,
        dependencies: Sequence[str],
        import_checks: Sequence[str] = (),
    ) -> dict[str, Any]:
        deps = [str(item).strip() for item in dependencies if str(item).strip()]
        checks = [str(item).strip() for item in import_checks if str(item).strip()]
        if not deps:
            python = Path(sys.executable).resolve()
            result = probe_python(python, checks) if checks else {"ok": True, "missing_modules": [], "runtime_usable": True}
            return {
                "plugin_key": plugin_key,
                "isolated": False,
                "required": False,
                "status": "ready" if result.get("ok") else "needs_attention",
                "env_dir": None,
                "python": str(python),
                "dependencies": [],
                "import_checks": checks,
                "missing_modules": list(result.get("missing_modules", [])),
                "toolchain": "stdlib",
            }

        target = self.env_dir(plugin_key, deps)
        assert target is not None
        python = _venv_python(target)
        uv = shutil.which("uv")
        toolchain = "uv" if uv else "venv"
        if not python.is_file():
            return {
                "plugin_key": plugin_key,
                "isolated": True,
                "required": True,
                "status": "installable",
                "env_dir": str(target),
                "python": str(python),
                "dependencies": deps,
                "import_checks": checks,
                "missing_modules": list(checks),
                "toolchain": toolchain,
                "message": "Isolated plugin environment has not been prepared yet.",
            }
        result = probe_python(python, checks)
        ready = bool(result.get("runtime_usable")) and not result.get("missing_modules") and result.get("dependency_check") != "failed"
        return {
            "plugin_key": plugin_key,
            "isolated": True,
            "required": True,
            "status": "ready" if ready else "installable",
            "env_dir": str(target),
            "python": str(python),
            "dependencies": deps,
            "import_checks": checks,
            "missing_modules": list(result.get("missing_modules", [])),
            "dependency_check": result.get("dependency_check", "not_run"),
            "toolchain": toolchain,
            "message": None if ready else "Isolated plugin environment is missing declared modules.",
        }

    def plan(
        self,
        plugin_key: str,
        dependencies: Sequence[str],
        import_checks: Sequence[str] = (),
    ) -> dict[str, Any]:
        status = self.probe(plugin_key, dependencies, import_checks)
        deps = status["dependencies"]
        steps: list[dict[str, Any]] = []
        notes: list[str] = []
        if status["status"] != "ready" and deps:
            target = Path(status["env_dir"])
            python = Path(status["python"])
            uv = shutil.which("uv")
            base_python = str(Path(sys.executable).resolve())
            if uv:
                if not python.is_file():
                    steps.append(
                        {
                            "automatic": True,
                            "scope": "plugin-venv",
                            "argv": [uv, "venv", "--no-config", "--python", base_python, str(target)],
                            "message": f"Create isolated plugin virtualenv at {target} using uv.",
                        }
                    )
                steps.append(
                    {
                        "automatic": True,
                        "scope": "plugin-venv",
                        "argv": [uv, "pip", "install", "--no-config", "--python", str(python), *deps],
                        "message": "Install declared plugin Python packages with uv.",
                    }
                )
            else:
                if not python.is_file():
                    steps.append(
                        {
                            "automatic": True,
                            "scope": "plugin-venv",
                            "argv": [base_python, "-m", "venv", str(target)],
                            "message": f"Create isolated plugin virtualenv at {target} using stdlib venv.",
                        }
                    )
                steps.append(
                    {
                        "automatic": True,
                        "scope": "plugin-venv",
                        "argv": [str(python), "-m", "pip", "install", "--disable-pip-version-check", *deps],
                        "message": "Install declared plugin Python packages with pip.",
                    }
                )
                notes.append("uv was not found on PATH; falling back to stdlib venv + pip.")
            notes.append("Hoploom's core virtualenv and global Python are never modified.")
        return {
            "ok": True,
            "action": "plan",
            "plugin_key": plugin_key,
            "ready": status["status"] == "ready",
            "status": status["status"],
            "capability": status,
            "steps": steps,
            "notes": notes,
        }

    def prepare(
        self,
        plugin_key: str,
        dependencies: Sequence[str],
        import_checks: Sequence[str] = (),
        *,
        timeout: int = 300,
    ) -> dict[str, Any]:
        if not 1 <= timeout <= 1800:
            raise ValueError("plugin dependency install timeout must be between 1 and 1800 seconds")
        initial = self.plan(plugin_key, dependencies, import_checks)
        if initial["ready"]:
            return {**initial, "action": "install", "results": []}

        environment = {
            **os.environ,
            "PIP_NO_INPUT": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "UV_NO_PROGRESS": "1",
        }
        results: list[dict[str, Any]] = []
        error_code: str | None = None
        error_message: str | None = None

        for step in initial["steps"]:
            argv = step.get("argv")
            if not argv:
                continue
            entry: dict[str, Any] = {"argv": argv}
            try:
                completed = run_installer(
                    argv,
                    timeout=timeout,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=environment,
                )
                entry["returncode"] = completed.returncode
                if completed.returncode != 0:
                    stderr = (completed.stderr or "").strip()
                    lowered = stderr.casefold()
                    if any(
                        marker in lowered
                        for marker in (
                            "temporary failure in name resolution",
                            "failed to establish a new connection",
                            "connection refused",
                            "nodename nor servname",
                            "offline",
                            "could not find a version",
                            "network is unreachable",
                            "dns",
                        )
                    ):
                        error_code = "offline_or_index_unavailable"
                        error_message = (
                            "Could not download plugin dependencies (offline or package index unreachable). "
                            "Pre-populate a local wheelhouse or retry when network access is available."
                        )
                    elif "no module named pip" in lowered or "ensurepip" in lowered:
                        error_code = "pip_unavailable"
                        error_message = (
                            "uv is not installed and this Python environment has no pip/ensurepip. "
                            "Install uv or python3-venv/pip and rerun 'hoploom plugin deps-install'."
                        )
                    else:
                        error_code = "install_failed"
                        error_message = (
                            "Plugin dependency installation failed; check network access, package versions, "
                            "and local Python tooling."
                        )
                    entry["error_code"] = error_code
                    results.append(entry)
                    break
            except subprocess.TimeoutExpired:
                error_code = "timeout"
                error_message = f"Plugin dependency installation timed out after {timeout} seconds."
                entry["error_code"] = error_code
                results.append(entry)
                break
            except OSError as exc:
                error_code = "command_unavailable"
                error_message = f"Required installer executable is unavailable: {exc}"
                entry["error_code"] = error_code
                results.append(entry)
                break
            results.append(entry)

        after = self.plan(plugin_key, dependencies, import_checks)
        if error_code is not None:
            after["status"] = "needs_attention"
            after["ok"] = False
            after["ready"] = False
            after["error_code"] = error_code
            after["message"] = error_message
        elif not after["ready"]:
            after["status"] = "needs_attention"
            after["ok"] = False
            after["error_code"] = "verification_failed"
            after["message"] = (
                "Dependencies installed, but declared import_checks are still missing after recheck."
            )
        after["action"] = "install"
        after["results"] = results
        return after

    def require_ready_python(
        self,
        plugin_key: str,
        dependencies: Sequence[str],
        import_checks: Sequence[str] = (),
    ) -> Path:
        probe = self.probe(plugin_key, dependencies, import_checks)
        if probe["status"] != "ready":
            raise PluginDependencyError(
                f"plugin {plugin_key!r} requires an isolated environment; run "
                f"'hoploom plugin deps-install {plugin_key}' first",
                error_code="needs_attention",
            )
        return Path(probe["python"])
