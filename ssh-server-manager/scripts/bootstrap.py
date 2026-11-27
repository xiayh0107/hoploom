#!/usr/bin/env python3
"""Prepare the source checkout or its matching published wheel in an isolated .venv."""

from __future__ import annotations

import argparse
import datetime as _datetime
import os
import re
import shutil
import subprocess
import sys
import venv
from pathlib import Path

from ssh_server_manager.dependencies import run_installer


ROOT = Path(__file__).resolve().parents[1]


def _run(argv: list[str], *, timeout: int = 600) -> bool:
    """Run a setup child quietly; package-manager output may contain credentials."""
    try:
        # When bootstrap itself is supervised by deps install, keep its children
        # in the supervisor's process group so cancellation remains scoped.
        runner = subprocess.run if os.environ.get("HOPLOOM_BOOTSTRAP_WRAPPED") == "1" else run_installer
        result = runner(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env={**os.environ, "PIP_NO_INPUT": "1", "UV_NO_PROGRESS": "1"},
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False
    return result.returncode == 0


def _python_path(environment: Path) -> Path:
    return environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _archive_environment(environment: Path, root: Path) -> Path:
    stamp = _datetime.datetime.now(_datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    archive = root / f".venv.broken-{stamp}"
    suffix = 1
    while archive.exists():
        archive = root / f".venv.broken-{stamp}-{suffix}"
        suffix += 1
    environment.rename(archive)
    return archive


def _preflight(python: Path, environment: Path) -> bool:
    code = (
        "import pathlib, sqlite3, ssl, sys; "
        "sys.exit(0 if sys.version_info >= (3, 10) "
        "and sys.prefix != sys.base_prefix "
        "and pathlib.Path(sys.prefix).resolve() == pathlib.Path(sys.argv[1]).resolve() else 1)"
    )
    return _run([str(python), "-I", "-c", code, str(environment)])


def _bootstrap_wheel(root: Path, wheel_version: str) -> int:
    environment = root / ".venv"
    if not environment.exists():
        venv.EnvBuilder(with_pip=True).create(environment)
    python = _python_path(environment)
    subprocess.run([str(python), "-m", "pip", "install", "--upgrade", "pip"], check=True)
    # The renamed distribution owns the same Python modules. Remove the old
    # distribution's metadata/files first, inside this checkout's venv only.
    legacy = subprocess.run(
        [str(python), "-m", "pip", "show", "ssh-server-manager"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if legacy.returncode == 0:
        subprocess.run([str(python), "-m", "pip", "uninstall", "-y", "ssh-server-manager"], check=True)
    subprocess.run([str(python), "-m", "pip", "install", "--only-binary=:all:", f"hoploom=={wheel_version}"], check=True)
    subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            "import sys; from ssh_server_manager import __version__, _native; "
            "assert __version__ == _native.version == sys.argv[1]",
            wheel_version,
        ],
        check=True,
    )
    print(f"Ready: {python}")
    return 0


def bootstrap(
    root: Path,
    *,
    dev: bool = False,
    python: str | None = None,
    installer: str = "auto",
    rebuild: bool = False,
) -> int:
    environment = root / ".venv"
    target = _python_path(environment)
    uv = shutil.which("uv") if installer != "pip" else None
    if installer == "uv" and not uv:
        print("uv was requested but is not on PATH.", file=sys.stderr)
        return 1

    if not shutil.which("cargo") or not shutil.which("rustc"):
        print(
            "Building this source checkout requires Rust. Install the pinned toolchain from rust-toolchain.toml, "
            "or install the published Hoploom wheel without a Rust compiler.",
            file=sys.stderr,
        )
        return 1

    if rebuild and environment.exists():
        try:
            archived = _archive_environment(environment, root)
        except OSError as exc:
            print(f"Could not preserve the existing .venv before rebuilding: {exc}", file=sys.stderr)
            return 1
        print(f"Preserved existing environment at {archived}", file=sys.stderr)
        target = _python_path(environment)

    if not environment.exists():
        interpreter = python or sys.executable
        create = (
            [uv, "venv", "--no-project", "--no-config", "--python", interpreter, str(environment)]
            if uv
            else [interpreter, "-m", "venv", str(environment)]
        )
        if not _run(create):
            print(
                "Could not create .venv. Use a working Python with --python PATH, "
                "or use --installer uv to avoid ensurepip. A partial environment was preserved.",
                file=sys.stderr,
            )
            return 1

    if not target.is_file():
        print(
            "Existing .venv has no Python executable. Preserve/rename it or rerun with --rebuild.",
            file=sys.stderr,
        )
        return 1
    if not _preflight(target, environment):
        print(
            "The existing .venv is unusable or older than Python 3.10. "
            "Use --rebuild with a working interpreter; the existing environment is preserved.",
            file=sys.stderr,
        )
        return 1

    legacy_check = [
        str(target),
        "-I",
        "-c",
        "from importlib.metadata import distribution; distribution('ssh-server-manager')",
    ]
    if _run(legacy_check):
        uninstall = (
            [uv, "pip", "uninstall", "--no-config", "--python", str(target), "ssh-server-manager"]
            if uv
            else [str(target), "-m", "pip", "uninstall", "-y", "ssh-server-manager"]
        )
        if not _run(uninstall):
            print("Could not remove the legacy distribution from this .venv.", file=sys.stderr)
            return 1

    requirement = f"{root}[test]" if dev else str(root)
    install = (
        [uv, "pip", "install", "--no-config", "--python", str(target), "-e", requirement]
        if uv
        else [str(target), "-m", "pip", "install", "--disable-pip-version-check", "-e", requirement]
    )
    if not _run(install):
        print(
            "Dependency installation failed. Check package-index/network access and the selected environment; "
            "no fallback to system Python was attempted.",
            file=sys.stderr,
        )
        return 1

    verify = (
        [uv, "pip", "check", "--no-config", "--python", str(target)]
        if uv
        else [str(target), "-m", "pip", "check"]
    )
    if not _run(verify):
        print("Installed packages have unresolved dependency conflicts.", file=sys.stderr)
        return 1
    print(f"Ready: {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--wheel",
        metavar="VERSION",
        help="install this exact published native wheel; never build from source",
    )
    parser.add_argument("--dev", action="store_true", help="also install the test extra")
    parser.add_argument("--rebuild", action="store_true", help="preserve the current .venv and create a replacement")
    parser.add_argument("--python", help="interpreter for a new .venv; uv also accepts a version such as 3.13")
    parser.add_argument(
        "--installer",
        choices=("auto", "uv", "pip"),
        default="auto",
        help="prefer existing uv, otherwise use venv/pip",
    )
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    if args.wheel:
        declared = re.search(
            r'__version__\s*=\s*"([^"]+)"',
            (root / "scripts/ssh_server_manager/__init__.py").read_text(encoding="utf-8"),
        )[1]
        if not re.fullmatch(r"\d+\.\d+\.\d+", args.wheel) or args.wheel != declared:
            parser.error("the published wheel version must match this Skill checkout")
        return _bootstrap_wheel(root, args.wheel)
    return bootstrap(
        root,
        dev=args.dev,
        python=args.python,
        installer=args.installer,
        rebuild=args.rebuild,
    )


if __name__ == "__main__":
    raise SystemExit(main())
