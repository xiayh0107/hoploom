"""The monitoring service is opt-in, bounded, and owns only its own work."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid

import pytest

from ssh_server_manager.cli import main
from ssh_server_manager.db import ConflictError, Database
from ssh_server_manager.heartbeat import HeartbeatService
from ssh_server_manager.operations import CancellationToken
from ssh_server_manager.ssh_runner import SSHRunner


@pytest.fixture
def db(tmp_path, monkeypatch):
    for key in ("DATA_DIR", "RUNTIME_DIR", "MANAGED_SSH_CONFIG", "ORIGINAL_SSH_CONFIG"):
        monkeypatch.setenv("SSM_" + key, str(tmp_path / key))
    return Database()


def add(db, alias, **kwargs):
    return db.create_server(alias=alias, hostname="127.0.0.1", username="fixture", **kwargs)


@pytest.fixture
def cli(capsys):
    def run(*args, code=0):
        assert main(["heartbeat", *args, "--json"]) == code
        return json.loads(capsys.readouterr().out)
    return run


def test_local_status_conflicts_and_validation_never_start_connections(db, cli, monkeypatch):
    add(db, "one")
    service = HeartbeatService(db)
    service.directory.mkdir(mode=0o700)
    # A recycled PID without a lock never authorizes killing anything.
    service._publish({"running": True, "pid": os.getpid(), "run_id": uuid.uuid4().hex})

    def denied(*_a, **_kw):
        pytest.fail("unexpected process or network access")

    monkeypatch.setattr("subprocess.Popen", denied)
    monkeypatch.setattr("socket.getaddrinfo", denied)
    monkeypatch.setattr("os.kill", denied)
    assert not cli("status")["running"] and not cli("stop")["running"]
    for args in (["--interval", "4"], ["--interval", "241"], ["--concurrency", "5"],
                 ["--timeout", "0"], ["--interval", "5", "--timeout", "8"],
                 ["--host", "one", "--host", "missing"]):
        assert not cli("start", *args, code=2)["ok"]
    assert db.get_server("one")["last_test_at"] is None


def test_status_publication_survives_a_concurrent_windows_reader(db, monkeypatch):
    service = HeartbeatService(db)
    service.directory.mkdir(mode=0o700)
    assert service.lock.acquire()
    state = {"running": True, "run_id": uuid.uuid4().hex, "checked": 1}
    try:
        service._publish(state)
        with service.state_path.open("rb") as reader:
            # Exercise the actual sharing conflict on Windows. Reproduce it
            # on POSIX where renaming an open file is normally allowed.
            if os.name != "nt":
                replace = os.replace

                def busy(source, target):
                    if not reader.closed:
                        error = PermissionError()
                        error.winerror = 5
                        raise error
                    replace(source, target)

                monkeypatch.setattr(os, "replace", busy)

            def release(_delay):
                if not reader.closed:
                    assert json.load(reader)["checked"] == json.loads(service.state_path.read_bytes())["checked"] == 1
                    reader.close()

            monkeypatch.setattr(time, "sleep", release)
            service._publish({**state, "checked": 2})
            assert reader.closed
        assert service.status()["checked"] == 2
    finally:
        service.lock.release()
    assert not service.status()["running"]


@pytest.mark.parametrize("code", [2, 5, 32, 33])
def test_transient_windows_read_conflict_does_not_report_a_stopped_service(db, monkeypatch, code):
    service = HeartbeatService(db)
    service.directory.mkdir(mode=0o700)
    assert service.lock.acquire()
    try:
        service._publish({"running": True, "run_id": uuid.uuid4().hex})
        read = Path.read_text
        attempts = []

        def read_status(path, **kwargs):
            if path == service.state_path:
                attempts.append(path)
                if len(attempts) == 1:
                    error = FileNotFoundError() if code == 2 else PermissionError()
                    error.winerror = code
                    raise error
            return read(path, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_status)
        assert service.status()["running"]
        assert len(attempts) == 2
    finally:
        service.lock.release()


def test_status_retry_rechecks_the_worker_lock_before_trusting_a_stale_record(db, monkeypatch):
    service = HeartbeatService(db)
    service.directory.mkdir(mode=0o700)
    assert service.lock.acquire()
    try:
        service._publish({"running": True, "run_id": uuid.uuid4().hex})
        read = Path.read_text

        def read_status(path, **kwargs):
            if path == service.state_path:
                monkeypatch.setattr(Path, "read_text", read)
                service.lock.release()
                error = PermissionError()
                error.winerror = 32
                raise error
            return read(path, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_status)
        assert not service.status()["running"]
    finally:
        service.lock.release()


def test_pollers_observe_complete_updates_until_the_worker_exits(db, monkeypatch):
    # Run the Windows coordination path on POSIX too, with real OS file locks.
    from unittest.mock import Mock
    from ssh_server_manager import heartbeat

    if os.name != "nt":
        windows_os = Mock(wraps=os)
        windows_os.name = "nt"
        monkeypatch.setattr(heartbeat, "os", windows_os)
    service = HeartbeatService(db)
    service.directory.mkdir(mode=0o700)
    state = {"running": True, "run_id": uuid.uuid4().hex, "checked": 0}
    assert service.lock.acquire()
    start = threading.Barrier(3, timeout=5)
    done = threading.Event()

    def poll():
        reader = HeartbeatService(db)
        last = 0
        start.wait()
        while not done.is_set():
            current = reader.status()
            assert current["running"] and current["checked"] >= last
            last = current["checked"]
            done.wait(0.001)
        assert reader.status()["checked"] == 50

    try:
        service._publish(state)
        with ThreadPoolExecutor(max_workers=2) as pool:
            readers = [pool.submit(poll) for _ in range(2)]
            try:
                start.wait()
                for n in range(1, 51):
                    service._publish({**state, "checked": n})
            finally:
                done.set()
            for reader in readers:
                reader.result()
    finally:
        service.lock.release()
    assert not service.status()["running"]
    assert (service.directory / "status.lock").exists()


@pytest.mark.parametrize("code", [2, 32, 33, 112])
def test_status_publication_bounds_retries_and_preserves_previous_record(db, monkeypatch, code):
    service = HeartbeatService(db)
    service.directory.mkdir(mode=0o700)
    service._publish({"checked": 1})
    delays = []

    def fail(*args):
        error = OSError()
        error.winerror = code
        raise error

    monkeypatch.setattr(time, "sleep", delays.append)
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        service._publish({"checked": 2})
    if code in (2, 112):
        assert not delays
    else:
        assert 0 < sum(delays) < 0.5
    assert {p.name for p in service.directory.iterdir()} == (
        {"status.json", "status.lock"} if os.name == "nt" else {"status.json"}
    )
    assert json.loads(service.state_path.read_text()) == {"checked": 1}


def test_stop_cancels_real_blocked_check_and_restart_has_a_new_identity(db, cli):
    service = HeartbeatService(db)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.settimeout(10)
        target = add(db, "pending", port=listener.getsockname()[1])
        try:
            first = cli("start", "--host", "pending", "--host", target["id"], "--timeout", "30")
            assert first["running"] and first["host_ids"] == [target["id"]]
            with listener.accept()[0] as connection:
                assert cli("status")["pid"] == first["pid"]
                assert cli("start", code=2)["error"] == "ConflictError"
                with pytest.raises(ConflictError):
                    service.stop(started_at="old instance")
                start = time.monotonic()
                assert not cli("stop")["running"]
                assert time.monotonic() - start < 8
                connection.settimeout(3)
                # A terminated Windows client can reset the socket instead of
                # sending FIN. Drain any greeting and still fail on a timeout.
                with suppress(ConnectionResetError):
                    while connection.recv(4096):
                        pass
            assert db.get_server("pending")["last_test_at"] is None
            db.delete_server("pending")
            second = cli("start")
            assert second["host_ids"] is None and second["started_at"] != first["started_at"]
            with pytest.raises(ConflictError):
                service.stop(started_at=first["started_at"])
        finally:
            service.stop()
    assert not cli("status")["running"]


def test_sweeps_bound_concurrency_pause_failed_hops_and_track_inventory(db, monkeypatch):
    for alias in ("one", "two", "three", "gate"):
        add(db, alias)
    add(db, "via", proxy_jumps=["gate"])
    monitor = HeartbeatService(db)
    runner, token = SSHRunner(db), CancellationToken()
    active, peak, calls = 0, 0, []
    lock = threading.Lock()

    def fake(host, config, **kwargs):
        nonlocal active, peak
        policy = config.read_text()
        assert "StrictHostKeyChecking yes" in policy and "ControlPath none" in policy
        assert "PermitLocalCommand no" in policy and "ClearAllForwardings yes" in policy
        with lock:
            calls.append(host["alias"])
            active += 1
            peak = max(active, peak)
        time.sleep(.03)
        with lock:
            active -= 1
        return "host-key-untrusted" if host["alias"] == "gate" else None

    monkeypatch.setattr(runner, "heartbeat", fake)
    with ThreadPoolExecutor(max_workers=2) as pool:
        def sweep(ids=None):
            calls.clear()
            return monitor.sweep(runner, pool, token, timeout=3, host_ids=ids)

        first = sweep()
        assert peak == 2 and first["checked"] == 4 and first["failed"] == 1
        assert "via" not in calls and len(first["paused_ids"]) == 2
        original = db.get_server("one")
        db.delete_server("one")
        add(db, "one")
        add(db, "new")
        assert sweep()["checked"] == 4
        assert "new" in calls and "gate" not in calls and "via" not in calls
        assert sweep([original["id"]])["checked"] == 0 and not calls
        db.record_test("gate", status="ok", latency_ms=1, error_code=None, message="verified")
        assert sweep([db.get_server("via")["id"]])["checked"] == 1 and calls == ["via"]
    assert not Path(os.environ["SSM_MANAGED_SSH_CONFIG"]).exists()
    assert not list(Path(os.environ["SSM_RUNTIME_DIR"]).glob("heartbeat-*"))


def test_heartbeat_cannot_overwrite_newer_tests_edits_or_recreated_hosts(db):
    initial = add(db, "host")
    assert db.record_heartbeat(initial, latency_ms=3, error_code=None)
    success = db.get_server("host")
    assert success["updated_at"] == initial["updated_at"]
    assert success["last_success_at"] and success["last_test_at"] == success["last_success_at"]
    assert db.record_heartbeat(success, latency_ms=8, error_code="connection-refused")
    failure = db.get_server("host")
    assert failure["last_success_at"] == success["last_success_at"]
    assert not db.record_heartbeat(success, latency_ms=10, error_code=None)
    db.record_test("host", status="ok", latency_ms=1, error_code=None, message="manual")
    assert not db.record_heartbeat(failure, latency_ms=10, error_code="timeout")
    assert db.get_server("host")["last_test_message"] == "manual"
    prior = db.get_server("host")
    db.update_server("host", username="other")
    assert not db.record_heartbeat(prior, latency_ms=8, error_code=None)
    assert db.get_server("host")["last_success_at"] is None
    db.delete_server("host")
    add(db, "host")
    assert not db.record_heartbeat(initial, latency_ms=3, error_code=None)
    assert db.get_server("host")["last_test_at"] is None
