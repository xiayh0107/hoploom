"""Local alert transitions. No test posts a real desktop notification."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import subprocess
import threading
from types import SimpleNamespace

import pytest

from ssh_server_manager import heartbeat_notifications as desktop
from ssh_server_manager.cli import main
from ssh_server_manager.db import Database, SCHEMA_VERSION
from ssh_server_manager.heartbeat import HeartbeatService
from ssh_server_manager.heartbeat_alerts import HISTORY_LIMIT
from ssh_server_manager.validation import ValidationError


@pytest.fixture
def service(tmp_path, monkeypatch):
    for key in ("DATA_DIR", "RUNTIME_DIR", "MANAGED_SSH_CONFIG", "ORIGINAL_SSH_CONFIG"):
        monkeypatch.setenv("SSM_" + key, str(tmp_path / key))
    database = Database()
    for alias in ("alpha", "beta"):
        database.create_server(alias=alias, hostname=alias + ".example.invalid", username="fixture")
    return HeartbeatService(database)


def beat(service, alias="alpha", error="timeout"):
    db = service.database
    assert db.record_heartbeat(db.get_server(alias), latency_ms=10, error_code=error)
    return service.snapshot()["alerts"]


def test_migrate_nine_to_ten_preserves_hosts_and_starts_silent(service):
    db = service.database
    before = db.list_servers()
    with db.transaction() as connection:
        connection.execute("DROP TABLE heartbeat_streaks")
        connection.execute("DROP TABLE heartbeat_events")
        connection.execute("PRAGMA user_version = 9")
    reopened = Database(db.path)
    with closing(reopened.connect()) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 10
    assert reopened.list_servers() == before
    for _ in range(4):
        assert beat(service) == {"settings": {"enabled": False, "failure_threshold": 3, "desktop_enabled": False},
                                 "offline_ids": [], "recent": []}


def test_outage_and_recovery_are_once_per_host_across_restarts(service):
    host_id = service.database.get_server("alpha")["id"]
    service.configure_alerts(enabled=True, failure_threshold=3)
    assert not beat(service)["recent"]
    assert not beat(service, "beta")["recent"]
    assert not beat(service, error="dns-failed")["recent"]
    restarted = HeartbeatService(Database(service.database.path))
    first = beat(restarted, error="connection-refused")
    assert first["offline_ids"] == [host_id]
    assert first["recent"][0]["kind"] == "offline" and first["recent"][0]["failures"] == 3
    assert beat(restarted, error="network-unreachable") == first
    assert beat(restarted, "beta", error=None) == first
    assert beat(restarted, error="authentication-failed") == first
    recovered = beat(service, error=None)
    assert recovered["offline_ids"] == []
    assert [event["kind"] for event in recovered["recent"]] == ["recovered", "offline"]
    assert recovered["recent"][0]["failures"] == 4
    assert beat(service, error=None) == recovered
    assert beat(service) == recovered
    assert beat(service, error=None) == recovered


@pytest.mark.parametrize("code", ["authentication-failed", "host-key-untrusted", "ssh-not-found", "ssh-failed"])
def test_non_network_errors_interrupt_pending_streaks(service, code):
    service.configure_alerts(enabled=True, failure_threshold=2)
    beat(service)
    beat(service, error=code)
    assert not beat(service)["recent"]
    assert len(beat(service)["recent"]) == 1
    db = service.database
    for _ in range(2):
        db.record_test("alpha", status="ok", latency_ms=1, error_code=None, message="checked")
    assert [e["kind"] for e in service.snapshot()["alerts"]["recent"]] == ["recovered", "offline"]


def test_settings_apply_live_and_disable_abandons_open_incidents(service):
    for threshold in (False, True, 0, 2.5, 31):
        with pytest.raises(ValidationError):
            service.configure_alerts(enabled=True, failure_threshold=threshold)
    service.configure_alerts(enabled=True, failure_threshold=3)
    beat(service)
    service.configure_alerts(enabled=True, failure_threshold=2)
    assert len(beat(service)["offline_ids"]) == 1
    service.configure_alerts(enabled=True, failure_threshold=1)
    assert len(beat(service)["recent"]) == 1
    saved = service.configure_alerts(enabled=False, failure_threshold=2)
    assert not saved["offline_ids"]
    assert beat(service, error=None) == beat(service) == saved
    service.configure_alerts(enabled=True, failure_threshold=2)
    assert len(beat(service)["recent"]) == 1
    assert len(beat(service)["recent"]) == 2


def test_cli_shares_the_policy_and_does_not_launch_monitoring(service, capsys):
    def cli(*args, code=0):
        assert main(["heartbeat", "alerts", *args, "--json"]) == code
        return json.loads(capsys.readouterr().out)

    assert not cli("enable", "--failures", "0", code=2)["ok"]
    assert not cli("status")["settings"]["enabled"]
    assert cli("enable", "--failures", "1", "--desktop")["settings"]["desktop_enabled"]
    assert beat(service)["recent"] == cli("status")["recent"]
    assert not cli("disable")["settings"]["enabled"]
    assert cli("enable")["settings"] == dict(enabled=True, failure_threshold=1, desktop_enabled=False)
    assert not service.status()["running"]


def test_worker_dispatches_committed_desktop_events_without_a_browser(service, monkeypatch):
    delivered = threading.Event()
    cancel = threading.Event()
    messages = []

    def send(title, body):
        messages.append((title, body))
        delivered.set()
        return True

    monkeypatch.setattr(desktop, "notify", send)
    watcher = threading.Thread(target=desktop.watch_notifications, args=(service.database, cancel), daemon=True)
    watcher.start()
    try:
        service.configure_alerts(enabled=True, failure_threshold=1, desktop_enabled=True)
        beat(service)
        assert delivered.wait(5)
        delivered.clear()
        beat(service)
        beat(service, error=None)
        assert delivered.wait(5)
        assert len(messages) == 2 and "offline" in messages[0][0] and "Back online" in messages[1][0]
    finally:
        cancel.set()
        watcher.join(4)
    assert not watcher.is_alive()


def test_duplicate_edits_and_deleted_profiles_do_not_raise_spurious_events(service):
    service.configure_alerts(enabled=True, failure_threshold=1)
    db = service.database
    original = db.get_server("alpha")
    with ThreadPoolExecutor(3) as pool:
        commits = list(pool.map(lambda _: db.record_heartbeat(original, latency_ms=1, error_code="timeout"), range(3)))
    assert sum(commits) == 1 and len(service.snapshot()["alerts"]["recent"]) == 1
    db.update_server("alpha", alias="renamed")
    assert service.snapshot()["alerts"]["offline_ids"] == [original["id"]]
    previous = db.get_server("renamed")
    db.update_server("renamed", hostname="new.example.invalid")
    assert not db.record_heartbeat(previous, latency_ms=1, error_code="timeout")
    assert beat(service, "renamed", None)["recent"] == []
    beat(service, "renamed")
    db.delete_server("renamed")
    assert not service.snapshot()["alerts"]["recent"]
    assert not service.snapshot()["alerts"]["offline_ids"]


def test_event_storage_failure_rolls_back_observation_and_counter(service):
    db = service.database
    service.configure_alerts(enabled=True, failure_threshold=1)
    with db.transaction() as connection:
        connection.execute("""CREATE TRIGGER reject_event BEFORE INSERT ON heartbeat_events
                              BEGIN SELECT RAISE(ABORT,'test rejection'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        beat(service)
    assert not db.get_server("alpha")["last_test_at"]
    assert not service.snapshot()["alerts"]["offline_ids"]


def test_history_is_bounded_and_desktop_batches_are_claimed_once(service, monkeypatch):
    messages = []
    monkeypatch.setattr(desktop, "notify", lambda title, body: messages.append((title, body)) or False)
    service.configure_alerts(enabled=True, failure_threshold=1)
    for index in range(HISTORY_LIMIT + 2):
        saved = beat(service, error=None if index % 2 else "timeout")
    assert len(saved["recent"]) == HISTORY_LIMIT and saved["recent"][-1]["id"] == 3
    desktop.deliver_pending(service.database)
    assert not messages
    service.configure_alerts(enabled=True, failure_threshold=1, desktop_enabled=True)
    beat(service)
    beat(service, "beta")
    desktop.deliver_pending(service.database)
    desktop.deliver_pending(service.database)
    assert len(messages) == 1
    assert "alpha" in messages[0][1] and "beta" in messages[0][1] and ".invalid" not in str(messages)
    assert service.snapshot()["alerts"]["recent"][0]["desktop_failed"]
    beat(service, error=None)
    service.configure_alerts(enabled=False, failure_threshold=1)
    desktop.deliver_pending(service.database)
    assert len(messages) == 1


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_desktop_command_treats_text_as_data_and_has_bounded_failure(monkeypatch, platform):
    calls = []
    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform=platform))
    monkeypatch.setenv("SystemRoot", "C:/Windows")
    monkeypatch.setenv("SSM_DATA_DIR", "/not-used")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: "/usr/bin/notify-send")

    def fake(command, **kwargs):
        calls.append((command, kwargs))
        raise subprocess.TimeoutExpired(command, 10)

    monkeypatch.setattr(subprocess, "run", fake)
    message = 'Alias "test" & $value'
    assert not desktop.notify("Hoploom", message)
    command, options = calls[0]
    assert not options.get("shell") and options["timeout"] <= 10
    assert "SSM_DATA_DIR" not in options["env"]
    if platform == "win32":
        assert message not in command[-1] and options["env"]["HOPLOOM_BODY"] == message
    else:
        assert command[-1] == message and message not in "".join(command[:-1])


@pytest.mark.parametrize("manual", [False, True])
def test_slurm_restriction_resets_outages_without_faking_a_recovery(service, manual):
    db = service.database
    service.configure_alerts(enabled=True, failure_threshold=2, desktop_enabled=True)
    beat(service, error=None)
    success = db.get_server("alpha")["last_success_at"]

    def restricted():
        if manual:
            db.record_test("alpha", status="failed", latency_ms=1, error_code="slurm-job-required", message="No job")
        else:
            beat(service, error="slurm-job-required")
        return service.snapshot()

    beat(service)
    for _ in range(3):
        snapshot = restricted()
        assert not snapshot["alerts"]["recent"] and not snapshot["alerts"]["offline_ids"]
        change = snapshot["changes"][0]
        assert change["availability"] == "failed" and change["last_test_error_code"] == "slurm-job-required"
        assert change["last_heartbeat_at"] == success
    assert not beat(service)["recent"]
    assert beat(service)["offline_ids"] == [db.get_server("alpha")["id"]]
    beat(service, alias="beta")
    beat(service, alias="beta")
    assert restricted()["alerts"]["offline_ids"] == [db.get_server("beta")["id"]]
    with closing(db.connect()) as connection:
        assert [row[0] for row in connection.execute(
            "SELECT server_id FROM heartbeat_events WHERE desktop_pending = 1"
        )] == [db.get_server("beta")["id"]]
    assert [event["kind"] for event in beat(service, error=None)["recent"]] == ["offline", "offline"]
