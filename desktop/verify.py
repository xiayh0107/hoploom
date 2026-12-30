"""Run the relocated, ad-hoc signed bundle against a disposable local inventory."""
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import plistlib
import secrets
import select
import signal
import socket
import subprocess
import tempfile
import time


def read_frame(stream) -> int:
    if not select.select([stream], [], [], 20)[0]:
        raise RuntimeError("Desktop server timed out")
    frame = stream.readline(8)
    if not frame.endswith(b"\n") or not frame[:-1].isdigit() or len(frame) > 6:
        raise RuntimeError("Unexpected desktop startup frame")
    return int(frame)


def local_get(port, path, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path, headers=headers)
        reply = connection.getresponse()
        return reply.status, reply.getheader("Set-Cookie"), reply.read()
    finally:
        connection.close()


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(5)


def verify(app: Path, root: Path, native: bool) -> None:
    # No inherited user credentials, Python paths, Homebrew or network proxy.
    env = {
        "HOME": str(root), "CFFIXED_USER_HOME": str(root), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "SSM_DATA_DIR": str(root / "data"), "SSM_RUNTIME_DIR": str(root / "run"),
        "SSM_ORIGINAL_SSH_CONFIG": str(root / "empty.conf"), "SSM_CACHE_DIR": str(root / "cache"),
        "SSM_MANAGED_SSH_CONFIG": str(root / "managed.conf"),
    }
    resources = app / "Contents/Resources"
    python = resources / "python/bin/python3.13"
    version = plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]
    server = [python, "-I", "-B", resources / "server.py"]
    invalid = subprocess.run(server, input=b"0.0.0 " + b"a" * 64 + b"\n", cwd=root, env=env,
                             capture_output=True, timeout=15)
    assert invalid.returncode == 2 and not invalid.stdout and not (root / "data").exists()
    # Helpers use isolated interpreters. Their imports must not modify the seal.
    subprocess.run([python, "-I", "-c", "import yaml, zipfile, ssh_server_manager.plugin_runtime"],
                   cwd=root, env=env, check=True, timeout=15)
    state = root / "run/ui-state.json"
    browser = subprocess.Popen(
        [python, "-I", "-B", "-m", "ssh_server_manager.cli", "ui", "--no-open", "--url-file", root / "launch"],
        cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while not (root / "launch").exists() and browser.poll() is None and time.monotonic() < deadline:
            time.sleep(.1)
        owner = state.read_bytes()
        web = json.loads(owner)
        assert web["pid"] == browser.pid
        child = subprocess.Popen(server, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, cwd=root, env=env)
        try:
            proof = secrets.token_hex(32)
            child.stdin.write(f"{version} {proof}\n".encode())
            child.stdin.flush()
            port = read_frame(child.stdout)
            assert port != web["port"]
            headers = {"X-Hoploom-Launch": proof}
            assert local_get(port, "/api/v1/runtime")[0] == 401
            assert local_get(port, "/", Origin="https://example.invalid", **headers)[0] == 403
            status, cookie, page = local_get(port, "/", **headers)
            assert status == 200 and cookie and proof.encode() not in page
            assert local_get(port, "/", **headers)[0] == 401
            session = cookie.split(";", 1)[0]
            runtime = json.loads(local_get(port, "/api/v1/runtime", Cookie=session)[2])
            assert runtime["version"] == version and runtime["shell"] == "desktop"
            assert json.loads(local_get(port, "/api/v1/hosts", Cookie=session)[2]) == []
            child.stdin.close()
            assert child.wait(timeout=12) == 0 and not child.stdout.read()
            with socket.socket() as sock:
                assert sock.connect_ex(("127.0.0.1", port)) != 0
        finally:
            stop(child)

        if native:
            smoke = [app / "Contents/MacOS/Hoploom", "--smoke-test"]
            unusable = root / "not-a-directory"
            unusable.touch()
            failed = subprocess.run(smoke, cwd=root, timeout=45, capture_output=True,
                                    env={**env, "SSM_DATA_DIR": str(unusable)})
            assert failed.returncode == 1 and not failed.stdout
            run = subprocess.run(smoke, cwd=root,
                                 env=env, timeout=45, capture_output=True)
            if run.returncode or run.stdout.strip() != b"Hoploom Desktop smoke passed":
                raise RuntimeError("Native WebKit did not reach the authenticated Hosts view")
        assert state.read_bytes() == owner and browser.poll() is None
        assert local_get(web["port"], "/api/v1/runtime")[0] == 401
    finally:
        # The CLI cleans its runtime record on foreground Ctrl-C. SIGTERM
        # can be replayed by Uvicorn before the CLI's finally block.
        if browser.poll() is None:
            browser.send_signal(signal.SIGINT)
            try:
                browser.wait(timeout=10)
            except subprocess.TimeoutExpired:
                stop(browser)
    assert not state.exists()
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    print(f"Verified Hoploom {version} relocation, isolated sessions, EOF shutdown and browser coexistence.")
    print("Native WebKit Hosts view passed." if native else "Not run: native WebKit view (--headless).")


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("app", type=Path)
    args.add_argument("--headless", action="store_true", help="skip WebKit on non-graphical build agents")
    options = args.parse_args()
    with tempfile.TemporaryDirectory(prefix="hoploom-", dir="/tmp") as directory:
        root = Path(directory).resolve()
        moved = root / "Move test" / "Hoploom.app"
        subprocess.run(["ditto", options.app.resolve(strict=True), moved], check=True)
        verify(moved, root, not options.headless)
