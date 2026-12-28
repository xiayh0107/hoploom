"""An environment is a registered SSH profile. Selecting one never starts SSH."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import subprocess

import pytest

from ssh_server_manager import audit, portable
from ssh_server_manager.application import ApplicationServices
from ssh_server_manager.cli import main
from ssh_server_manager.db import ConflictError, Database, NotFoundError
from ssh_server_manager.host_metadata import availability
from ssh_server_manager.ssh_runner import SSHRunner


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    for key, name in (("DATA_DIR", "data"), ("RUNTIME_DIR", "run"), ("MANAGED_SSH_CONFIG", "managed"),
                      ("ORIGINAL_SSH_CONFIG", "missing")):
        monkeypatch.setenv("SSM_" + key, str(tmp_path / name))
    db = Database()
    for alias in ("alpha", "beta", "gamma"):
        db.create_server(alias=alias, hostname=alias + ".invalid", username="demo", notes="local notes")
    return db


@pytest.fixture
def cli(capsys):
    def invoke(*args, code=0):
        assert main([*args, "--json"]) == code
        return json.loads(capsys.readouterr().out)
    return invoke


def test_list_default_and_conversations_are_local_and_independent(inventory, cli, monkeypatch):
    def deny(*_args, **_kwargs):
        pytest.fail("routing touched a remote or the vault")

    monkeypatch.setattr("ssh_server_manager.cli.SSHRunner", deny)
    monkeypatch.setattr("ssh_server_manager.cli.get_vault", deny)
    monkeypatch.setattr("socket.getaddrinfo", deny)
    before = portable.export_document(inventory)
    assert cli("env", "default")["target"] is None
    assert [row["alias"] for row in cli("env", "list")] == ["alpha", "beta", "gamma"]
    default = cli("env", "default", "ALPHA")["target"]
    assert default["is_default"] and default["availability"] == "unknown"
    assert default["last_heartbeat_at"] is None
    assert cli("server", "list")[0]["is_default"]
    first = cli("env", "use", "beta")
    second = cli("env", "use", "gamma")
    assert first["session"] and first["session"] != second["session"]
    cli("env", "use", "missing", "--session", first["session"], code=2)
    assert cli("env", "current", "--session", first["session"])["target"]["alias"] == "beta"
    for invalid in ("", " leading-space", "trailing-space ", "bad/name", "a" * 64):
        assert "session" in cli("env", "use", "alpha", "--session", invalid, code=2)["message"]
    cli("env", "use", "beta", "--session", second["session"])
    cli("env", "reset", "--session", second["session"])
    assert not cli("env", "current", "--session", second["session"], code=2)["ok"]
    selected = cli("env", "list", "--session", first["session"])
    assert [item["alias"] for item in selected if item["is_selected"]] == ["beta"]
    assert [item["alias"] for item in selected if item["is_default"]] == ["alpha"]
    assert "local notes" not in json.dumps(selected) and "credential" not in json.dumps(selected)
    assert cli("env", "current")["target"] == default
    assert first["session"] not in audit.audit_path().read_text()
    assert portable.export_document(inventory) == before
    cli("env", "default", "--clear")
    assert cli("env", "default")["target"] is None
    assert cli("env", "current", "--session", first["session"])["target"]["alias"] == "beta"


@pytest.mark.parametrize("changes", [{"username": "other"}, {"port": 2222}, {"hostname": "replacement.invalid"}])
def test_switches_follow_rename_but_never_follow_another_login(inventory, changes):
    db = inventory
    db.set_execution_target("alpha")
    db.set_execution_target("alpha", session="a")
    db.set_execution_target("beta", session="b")
    db.record_test("alpha", status="ok", latency_ms=1, error_code=None, message="ok")
    db.update_server("alpha", alias="renamed")
    db.create_server(alias="alpha", hostname="unrelated.invalid", username="demo")
    assert db.execution_target()["alias"] == db.execution_target("a")["alias"] == "renamed"
    old = db.get_server("renamed")
    db.update_server("renamed", **changes)
    assert db.execution_target() is db.execution_target("a") is None
    assert db.execution_target("b")["alias"] == "beta"
    stale = db.record_test(old["id"], status="ok", latency_ms=2, error_code=None, message="late",
                           expected_endpoint=(old["hostname"], old["port"]), expected_username=old["username"])
    assert stale["last_success_at"] is None


def test_remove_preserves_dependencies_and_never_falls_back_to_default(inventory, cli, monkeypatch):
    db = inventory
    calls = []
    monkeypatch.setattr("ssh_server_manager.tunnels.close_for_server", lambda db, host, *, actor: calls.append((host, actor)))
    db.update_server("gamma", proxy_jumps=["alpha"])
    credential = db.create_credential(label="kept", kind="agent")
    host = db.update_server("alpha", credential_id=credential["id"])
    db.set_execution_target("alpha")
    db.set_execution_target("alpha", session="a")
    assert "cancelled" in cli("env", "remove", "alpha", code=2)["message"]
    assert "ProxyJump" in cli("env", "remove", "alpha", "--yes", code=2)["message"]
    assert calls == []
    assert db.execution_target()["id"] == db.execution_target("a")["id"] == host["id"]
    db.update_server("gamma", proxy_jumps=[])
    assert cli("env", "remove", "alpha", "--yes")["alias"] == "alpha"
    assert calls == [(host["id"], "cli")]
    assert db.execution_target() is db.execution_target("a") is None
    assert db.get_credential("kept")["id"] == credential["id"]
    db.create_server(alias="alpha", hostname="unrelated.invalid", username="demo")
    db.set_execution_target("beta")
    rows = cli("env", "list", "--session", "a")
    assert len(rows) == 3 and not any(row["is_selected"] for row in rows)
    assert cli("server", "test", "--session", "a", code=2)["error_code"] == "environment-not-selected"
    with pytest.raises(NotFoundError):
        db.get_server(host["id"])


def test_ambiguous_host_id_never_routes_to_a_different_profile(inventory, cli):
    target = inventory.set_execution_target("alpha")
    inventory.create_server(alias=target["id"], hostname="other.invalid", username="demo")
    with pytest.raises(ConflictError):
        ApplicationServices(inventory).hosts.get(target["id"])
    with pytest.raises(ConflictError):
        inventory.resolve_skills([target["id"]])
    assert cli("server", "test", "--default", code=2)["error"] == "ConflictError"


def test_explicit_execution_uses_one_selected_host_and_never_replays(inventory, monkeypatch, capsys):
    db = inventory
    db.set_execution_target("alpha")
    db.set_execution_target("beta", session="chat")
    calls = []

    def capture(self, args, **_kwargs):
        assert "StrictHostKeyChecking=yes" in args
        calls.append(args[-2])
        if args[-2] == "beta":
            return subprocess.CompletedProcess(args, 255, "", "Connection refused")
        return subprocess.CompletedProcess(args, 0, "command output", "")

    monkeypatch.setattr(SSHRunner, "_capture", capture)
    monkeypatch.setattr("ssh_server_manager.ssh_runner.collect_probe_metadata", lambda *_a, **_kw: {})
    assert main(["server", "test", "--default", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["alias"] == "alpha"
    assert main(["exec", "--session", "chat", "--json", "--", "uptime"]) == 255
    failure = json.loads(capsys.readouterr().out)
    assert calls == ["alpha", "beta"]
    assert failure["error_code"] == "connection-refused"
    assert failure["recovery"]["verify_outcome"] is True
    assert failure["recovery"]["automatic_retry"] is False
    assert [item["alias"] for item in failure["recovery"]["candidates"]] == ["alpha", "gamma"]
    assert db.execution_target("chat")["alias"] == "beta"
    assert availability(db.get_server("beta"))["availability"] == "unreachable"
    assert main(["exec", "gamma", "--json", "--", "uptime"]) == 0
    assert calls == ["alpha", "beta", "gamma"]
    assert db.get_server("gamma")["last_success_at"]
    assert "command output" not in db.get_server("gamma")["last_test_message"]
    assert db.execution_target("chat")["alias"] == "beta"
    for options in ([], ["alpha", "--default"], ["--session", "chat", "--default"]):
        with pytest.raises(SystemExit):
            main(["exec", *options, "--", "uptime"])
    assert calls == ["alpha", "beta", "gamma"]


def test_nonzero_command_and_local_timeout_do_not_mark_host_down(inventory, monkeypatch):
    runner = SSHRunner(inventory, ssh_binary="ssh")
    hosts = ApplicationServices(inventory).hosts
    monkeypatch.setattr(runner, "_capture", lambda *_a, **_kw: subprocess.CompletedProcess([], 1, "", "Permission denied"))
    result = runner.execute("alpha", ["false"], capture=True)
    assert not hosts.recovery(result)
    assert inventory.get_server("alpha")["last_test_at"] is None

    def timeout(*_a, **_kw):
        raise subprocess.TimeoutExpired("ssh", 5)

    monkeypatch.setattr(runner, "_capture", timeout)
    result = runner.execute("alpha", ["uptime"], capture=True)
    assert result["returncode"] == 124 and not hosts.recovery(result)
    assert inventory.get_server("alpha")["last_test_at"] is None


@pytest.mark.parametrize(("code", "state"), [
    ("dns-failed", "unreachable"), ("connection-refused", "unreachable"), ("timeout", "unreachable"),
    ("authentication-failed", "failed"), ("host-key-untrusted", "failed"), ("ssh-not-found", "failed"),
])
def test_availability_ages_and_keeps_the_last_success(inventory, code, state):
    db = inventory
    ok = db.record_test("alpha", status="ok", latency_ms=1, error_code=None, message="ok")
    assert availability(ok)["availability"] == "online"
    failed = db.record_test("alpha", status="failed", latency_ms=2, error_code=code, message="failed")
    result = availability(failed)
    assert result["availability"] == state
    assert result["last_heartbeat_at"] == ok["last_test_at"]
    expires = datetime.fromisoformat(result["status_expires_at"])
    assert expires == datetime.fromisoformat(failed["last_test_at"]) + timedelta(minutes=5)
    assert availability(failed, now=expires)["availability"] == "stale"
    assert availability(ok, now=datetime(2000, 1, 1, tzinfo=timezone.utc))["availability"] != "online"
    assert availability({**ok, "last_test_at": "invalid"})["availability"] == "unknown"
