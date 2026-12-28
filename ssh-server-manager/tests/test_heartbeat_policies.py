"""Per-profile schedules and alert settings never expand the monitoring scope."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json

import pytest

from ssh_server_manager.cli import main
from ssh_server_manager.db import ConflictError, Database, NotFoundError
from ssh_server_manager.heartbeat import HeartbeatSchedule, HeartbeatService
from ssh_server_manager.heartbeat_notifications import deliver_pending
from ssh_server_manager.operations import CancellationToken
from ssh_server_manager.ssh_runner import SSHRunner
from ssh_server_manager.validation import ValidationError


@pytest.fixture
def service(monkeypatch, tmp_path):
    for key in ("DATA_DIR", "RUNTIME_DIR", "ORIGINAL_SSH_CONFIG", "MANAGED_SSH_CONFIG"):
        monkeypatch.setenv("SSM_" + key, str(tmp_path / key))
    db = Database()
    for alias in ("alpha", "beta", "other"):
        db.create_server(id="id-" + alias, alias=alias, hostname="127.0.0.1", username="fixture")
    return HeartbeatService(db)


def test_independent_monotonic_deadlines_react_to_edits_without_restarting(service):
    schedule = HeartbeatSchedule(30, ["id-alpha", "id-beta"])
    service.configure_hosts(["id-other"], {"interval": 5})
    service.configure_hosts(["id-alpha"], {"interval": 10})
    with closing(service.database.connect()) as reader:
        assert schedule.due(reader, 100) == {"id-alpha": 10, "id-beta": 30}
        assert schedule.due(reader, 109) is None
        assert schedule.due(reader, 110) == {"id-alpha": 10}
        service.configure_hosts(["id-alpha"], {"interval": 60})
        assert schedule.due(reader, 120) is None
        assert schedule.due(reader, 130) == {"id-beta": 30}
        service.configure_hosts(["id-alpha"], {"interval": 5})
        assert schedule.due(reader, 132) == {"id-alpha": 5}
        assert schedule.due(reader, 132.1) is None
        service.configure_hosts(["id-alpha"], {"interval": None})
        assert schedule.due(reader, 160) == {"id-beta": 30}
        assert schedule.due(reader, 162) == {"id-alpha": 30}
        # Long gaps produce one due batch, never a catch-up burst.
        assert schedule.due(reader, 999) == {"id-alpha": 30, "id-beta": 30}
        assert schedule.due(reader, 1000) is None


def test_due_batches_bound_timeouts_and_respect_paused_slower_jump(service, monkeypatch):
    db = service.database
    db.update_server("beta", proxy_jumps=["alpha"])
    db.record_test("alpha", status="failed", latency_ms=None, error_code="authentication-failed", message="paused")
    runner = SSHRunner(db)
    calls = []
    monkeypatch.setattr(runner, "heartbeat", lambda host, _path, **kw: calls.append((host["alias"], kw["timeout"])))
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = service.sweep(runner, pool, CancellationToken(), host_ids=None, timeout=15,
                               due={"id-beta": 10, "id-other": 5})
        assert calls == [("other", 5)] and set(result["paused_ids"]) == {"id-alpha", "id-beta"}
        db.record_test("alpha", status="ok", latency_ms=2, error_code=None, message="verified")
        result = service.sweep(runner, pool, CancellationToken(), host_ids=None, timeout=15, due={"id-beta": 10})
        assert calls[-1] == ("beta", 10) and not result["paused_ids"]
        db.update_server("other", proxy_jumps=["beta"])
        calls.clear()
        monkeypatch.setattr(runner, "heartbeat", lambda host, *_a, **_kw: calls.append(host["alias"]) or "authentication-failed")
        result = service.sweep(runner, pool, CancellationToken(), host_ids=["id-alpha", "id-other"], timeout=5,
                               due={"id-alpha": 5, "id-other": 5})
        assert calls == ["alpha"] and set(result["paused_ids"]) == {"id-alpha", "id-other"}
    runner.close()


def test_patches_merge_and_reset_by_id_without_editing_the_host_or_scope(service):
    db = service.database
    original = db.list_servers()
    first = service.configure_hosts(["id-alpha"], {"interval": 17, "enabled": False})
    saved = service.configure_hosts(["id-alpha", "id-beta"], {"failure_threshold": 2})
    assert saved["policies"] == {
        "id-alpha": {"interval": 17, "enabled": False, "failure_threshold": 2},
        "id-beta": {"failure_threshold": 2},
    }
    assert db.list_servers() == original and not service.status()["running"]
    assert HeartbeatService(Database(db.path)).snapshot()["policies"] == saved["policies"]
    assert service.snapshot(policy_cursor=saved["policy_cursor"])["policies"] is None
    with pytest.raises(ConflictError):
        service.configure_hosts(["id-alpha"], {"interval": 5}, policy_cursor=first["policy_cursor"])
    with pytest.raises(NotFoundError):
        service.configure_hosts(["id-alpha", "missing"], {"enabled": True})
    assert service.snapshot()["policies"] == saved["policies"]
    db.update_server("alpha", alias="renamed")
    assert service.host_policies(["renamed"], {})[0]["overrides"]["interval"] == 17
    service.configure_hosts(["id-alpha", "id-beta"], {"failure_threshold": None})
    assert service.snapshot()["policies"] == {"id-alpha": {"interval": 17, "enabled": False}}
    previous = service.snapshot()["policy_cursor"]
    db.delete_server("renamed")
    db.create_server(alias="id-alpha", hostname="new.example.invalid", username="fixture")
    assert service.snapshot(policy_cursor=previous)["policies"] == {}
    with pytest.raises(NotFoundError):
        service.configure_hosts(["id-alpha"], {"interval": 5})


@pytest.mark.parametrize("bad", [{}, {"interval": 4}, {"interval": 241}, {"interval": True},
                                  {"enabled": 1}, {"desktop_enabled": "off"}, {"failure_threshold": 31},
                                  {"failure_threshold": 0}, {"command": "invalid"}])
def test_validation_rejects_bad_fields_and_invalid_bulk_selection(service, bad):
    with pytest.raises(ValidationError):
        service.configure_hosts(["id-alpha", "id-beta"], bad)
    for ids in ([], ["id-beta", "id-beta"], ["id-alpha"] * 65):
        with pytest.raises(ValidationError):
            service.configure_hosts(ids, {"interval": 6})
    assert not service.snapshot()["policies"]


def test_web_and_desktop_overrides_apply_to_only_the_intended_host(service, monkeypatch):
    db = service.database
    sent = []
    monkeypatch.setattr("ssh_server_manager.heartbeat_notifications.notify",
                        lambda title, body: sent.append(body) or True)

    def check(alias, error="timeout"):
        assert db.record_heartbeat(db.get_server(alias), latency_ms=4, error_code=error)

    service.configure_hosts(["id-alpha"], {"enabled": True, "failure_threshold": 2, "desktop_enabled": True})
    service.configure_hosts(["id-beta"], {"enabled": False})
    check("alpha")
    check("beta")
    assert not service.alerts()["recent"]
    service.configure_alerts(enabled=True, failure_threshold=1, desktop_enabled=True)
    check("beta")
    check("alpha")
    check("other")
    assert set(service.alerts()["offline_ids"]) == {"id-alpha", "id-other"}
    service.configure_alerts(enabled=False)
    assert service.alerts()["offline_ids"] == ["id-alpha"]
    deliver_pending(db)
    assert len(sent) == 1 and "alpha" in sent[0] and "other" not in sent[0]
    check("alpha", None)
    assert service.alerts()["recent"][0]["kind"] == "recovered"
    service.configure_hosts(["id-alpha"], {"desktop_enabled": False})
    deliver_pending(db)
    assert len(sent) == 1
    check("alpha")
    check("alpha")
    assert service.alerts()["offline_ids"] == ["id-alpha"]
    service.configure_hosts(["id-alpha"], {"enabled": None})
    check("alpha", None)
    assert not service.alerts()["offline_ids"] and service.alerts()["recent"][0]["kind"] == "offline"


def test_cli_read_batch_partial_update_and_reset(service, capsys):
    def cli(*args, code=0):
        assert main(["heartbeat", "policy", "--host", "alpha", *args, "--json"]) == code
        return json.loads(capsys.readouterr().out)

    assert cli()["hosts"][0]["overrides"] == {}
    saved = cli("--host", "beta", "--interval", "12", "--failures", "1", "--alerts", "on", "--desktop", "off")
    assert len(saved["hosts"]) == 2 and saved["hosts"][1]["effective"]["interval"] == 12
    assert not cli("--host", "missing", "--alerts", "off", code=2)["ok"]
    assert not cli("--reset", "--interval", "45", code=2)["ok"]
    partial = cli("--interval", "default")["hosts"][0]
    assert "interval" not in partial["overrides"] and partial["effective"]["enabled"]
    assert cli("--reset")["hosts"][0]["overrides"] == {}
    assert set(service.snapshot()["policies"]) == {"id-beta"}
