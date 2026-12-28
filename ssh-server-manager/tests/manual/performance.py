"""Local performance gates. Run with the project test environment, without any user hosts."""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from modern_fixture import fixture_environment, seed_inventory

from ssh_server_manager.application import ApplicationServices


def measure(count, function, warmup=1):
    for _ in range(warmup):
        function()
    times = []
    for _ in range(count):
        start = time.perf_counter()
        function()
        times.append((time.perf_counter() - start) * 1000)
    times.sort()
    return {"samples": count, **{f"p{p}_ms": round(times[math.ceil(count * p / 100) - 1], 2)
                                for p in (50, 95)}}


def run(count):
    with fixture_environment() as lab:
        database = lab["database"]
        seed_inventory(database)
        services = ApplicationServices(database)
        root = lab["root"]
        payload = b"x" * (256 * 1024)
        (lab["remote"] / "sample.bin").write_bytes(payload)
        copy = root / "copy.bin"

        def inventory():
            if len(services.hosts.list()) != 500:
                raise RuntimeError("host count")

        def check():
            if not services.diagnostics.test("direct")["ok"]:
                raise RuntimeError("SSH")

        def listing():
            result = services.files.list_directory("direct", "/large", enrich=False)
            if result["total"] != 5005 or not result["truncated"]:
                raise RuntimeError("large listing")

        def download():
            services.files.download("direct", "/sample.bin", copy)
            if copy.read_bytes() != payload:
                raise RuntimeError("download")
            copy.unlink()

        def doctor():
            # A new interpreter includes startup and real dependency detection.
            cli = Path(__file__).resolve().parents[2] / "scripts" / "hoploom.py"
            result = subprocess.run([sys.executable, str(cli), "doctor", "--json"],
                                    env={**os.environ, "HOME": str(root), "USERPROFILE": str(root)},
                                    cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
            if result.returncode or not json.loads(result.stdout)["ok"]:
                raise RuntimeError("doctor")

        try:
            return {"os": platform.system(), "python": platform.python_version(),
                    "list_500": measure(100, inventory, warmup=5), "doctor": measure(count, doctor),
                    "ssh_test": measure(count, check), "list_5005": measure(count, listing),
                    "download_256k": measure(count, download)}
        finally:
            services.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()
    if not 1 <= args.samples <= 1000:
        parser.error("choose 1 to 1000 samples")
    logging.getLogger("paramiko").setLevel(logging.CRITICAL)
    try:
        report = run(args.samples)
    except Exception as exc:
        print(json.dumps({"ok": False, "reason": type(exc).__name__}))
        return 1
    report["ok"] = report["list_500"]["p95_ms"] <= 300
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
