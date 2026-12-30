"""Build a local Apple Silicon preview from the same Hoploom wheel as the CLI."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent / "ssh-server-manager"
VERSION = tomllib.loads((PROJECT / "pyproject.toml").read_text())["project"]["version"]
PYTHON_URL = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/"
    "cpython-3.13.18%2B20261215-aarch64-apple-darwin-install_only_stripped.tar.gz"
)
PYTHON_SHA256 = "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8"


def run(*cmd) -> None:
    subprocess.run(cmd, check=True)


def build(wheel: Path, out: Path, temp: Path, archive: Path | None, dependencies: Path | None) -> None:
    if not wheel.name.startswith(f"hoploom-{VERSION}-cp310-abi3-macosx_") or not wheel.name.endswith("_arm64.whl"):
        raise SystemExit("Expected an arm64 Hoploom wheel matching the source version")
    if archive is None:
        archive = temp / "python.tar.gz"
        run("curl", "--proto", "=https", "--retry", "3", "-fsSL", PYTHON_URL, "-o", archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise SystemExit("Refusing an unverified Python archive")

    app = temp / "Hoploom.app"
    resources = app / "Contents/Resources"
    binaries = app / "Contents/MacOS"
    resources.mkdir(parents=True)
    binaries.mkdir()
    with tarfile.open(archive, "r:gz") as package:
        package.extractall(resources, filter="data")
    python = resources / "python/bin/python3.13"
    pip = [python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check"]
    install = [*pip, "install", "--no-compile", "--no-cache-dir", "--only-binary=:all:"]
    source = ["--no-index", "--find-links", dependencies] if dependencies else []
    run(*install, *source, "--require-hashes", "-r", HERE / "requirements-macos-arm64.txt")
    # A release directory can contain other builds of the same version. Expose
    # exactly one to pip, without embedding an absolute direct_url.json path.
    selected = temp / "selected"
    selected.mkdir()
    shutil.copyfile(wheel, selected / wheel.name)
    run(*install, "--no-index", "--no-deps", "--find-links", selected, "hoploom==" + VERSION)
    run(*pip, "check")
    run(python, "-I", "-B", "-c",
        "from ssh_server_manager import __version__, _native; import sys; "
        "assert __version__ == sys.argv[1] and _native.version == __version__", VERSION)
    # pip-generated console scripts contain absolute paths to the build machine.
    # The bundle launches the interpreter directly, including for AskPass.
    for entry in python.parent.iterdir():
        if entry.name not in {"python", "python3", "python3.13"}:
            entry.unlink()
    shutil.copyfile(HERE / "server.py", resources / "server.py")
    shutil.copyfile(HERE.parent / "LICENSE", resources / "LICENSE.txt")
    with (app / "Contents/Info.plist").open("wb") as output:
        plistlib.dump({
            "CFBundleExecutable": "Hoploom", "CFBundleName": "Hoploom", "CFBundlePackageType": "APPL",
            "CFBundleIdentifier": "io.github.xiayh0107.hoploom.preview", "CFBundleIconFile": "Hoploom.icns",
            "CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "14.0", "NSHighResolutionCapable": True,
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        }, output)
    iconset = temp / "Hoploom.iconset"
    iconset.mkdir()
    run("xcrun", "swift", HERE / "Icon.swift", iconset)
    run("iconutil", "-c", "icns", iconset, "-o", resources / "Hoploom.icns")
    run("xcrun", "swiftc", "-O", "-parse-as-library", "-target", "arm64-apple-macosx14.0",
        HERE / "Hoploom.swift", "-o", binaries / "Hoploom")
    # Isolated plugin and helper interpreters may ignore environment flags.
    # A bytecode cache created inside the signed resources breaks the seal.
    runtime = resources / "python"
    for path in [runtime, *runtime.rglob("*")]:
        if not path.is_symlink() and path.is_dir():
            path.chmod(path.stat().st_mode & ~0o222)
    run("codesign", "--force", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    app.rename(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wheel", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="a new .app path")
    parser.add_argument("--python-archive", type=Path, help="cached, pinned standalone Python")
    parser.add_argument("--dependencies", type=Path, help="offline directory of hash-locked wheels")
    args = parser.parse_args()
    if sys.platform != "darwin" or platform.machine() != "arm64":
        parser.error("The preview targets macOS on Apple Silicon")
    out = args.output.absolute()
    if out.suffix != ".app" or out.exists() or out.is_symlink():
        parser.error("Supply a new .app path. This tool never replaces an existing app.")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        build(args.wheel.resolve(strict=True), out, Path(tmp), args.python_archive, args.dependencies)
    print(f"Built local Hoploom {VERSION} preview at {out}")


if __name__ == "__main__":
    main()
