"""The public task contract is tested on actual transports, not prose comparisons."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shlex
import shutil

import pytest

from ssh_server_manager import cli, mcp_server, task_results
from ssh_server_manager.db import Database
from ssh_server_manager.remote_files import file_error_code
from ssh_server_manager.ssh_runner import FileOperationError, SSHRunner

CASES = json.loads((Path(__file__).parents[1] / "contracts" / "agent-tasks.golden.json").read_text())


def test_published_task_examples_match_the_executable_contract():
    guide = (Path(__file__).parents[1] / "docs" / "agent-tasks.md").read_text(encoding="utf8")
    commands = re.findall(r"```bash\n(.*?)\n```", guide, re.S)
    examples = re.findall(r"```json\n(.*?)\n```", guide, re.S)
    assert len(CASES) == len(commands) == len(examples) == 6
    for case, line, example in zip(CASES, commands, examples):
        assert shlex.split(line) == ["hoploom", *case["cli"]]
        assert json.loads(example) == case["expected"]
        if case["tool"]:
            assert f"`{case['tool']}`" in guide


def rpc(server, tool, args):
    return server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                  "params": {"name": tool, "arguments": args}})


def payload(response):
    return json.loads(response["result"]["content"][0]["text"])


@pytest.fixture(scope="module")
def lab():
    pytest.importorskip("paramiko")
    if not shutil.which("ssh") or not shutil.which("sftp"):
        pytest.skip("OpenSSH required for the loopback contract")
    from manual.modern_fixture import fixture_environment
    with fixture_environment() as fixture:
        db = fixture["database"]
        db.create_tunnel("direct", name="lab", kind="local", forward="8081:localhost:80")
        yield fixture


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["expected"]["action"])
def test_six_task_contracts(lab, case, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(case["cli"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] and report["task"] == case["expected"]
    if case["tool"] is None:
        assert report["direction"] == "download"
        assert (tmp_path / "copy.txt").read_bytes() == (lab["remote"] / "existing.txt").read_bytes()
        return
    server = mcp_server.McpServer(lab["database"], policy=mcp_server.Policy(
        allow_remote=True, allow_exec=True, allow_commands=["true"]))
    response = payload(rpc(server, case["tool"], case["arguments"]))
    assert response["task"] == case["expected"]
    if case["tool"] == "list_hosts":
        assert {h["alias"] for h in report["hosts"]} == set(lab["hosts"])
        assert all("credential_id" not in host and "notes" not in host for host in report["hosts"])
    elif case["tool"] == "list_tunnels":
        assert report["tunnels"][0]["running"] is False
    elif case["tool"] == "run_command":
        assert "stdout" not in report and "stderr" not in report and report["returncode"] == 0


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for key in ("DATA_DIR", "RUNTIME_DIR", "ORIGINAL_SSH_CONFIG", "MANAGED_SSH_CONFIG"):
        monkeypatch.setenv("SSM_" + key, str(tmp_path / key))
    db = Database()
    db.create_server(id="direct-id", alias="direct", hostname="127.0.0.1", username="fixture")
    return db


@pytest.mark.parametrize(("code", "next_step", "retryable"), [
    ("authentication-failed", "review-credential", False),
    ("slurm-job-required", "check-slurm-allocation", False),
    ("dns-failed", "check-dns", True),
    ("timeout", "check-route", True),
    ("host-key-untrusted", "verify-fingerprint", False),
    ("permission_denied", "check-permissions", False),
])
def test_failed_checks_match_across_clients(isolated, monkeypatch, capsys, code, next_step, retryable):
    monkeypatch.setattr(SSHRunner, "test", lambda *args, **kw: dict(
        alias="direct", ok=False, error_code=code, latency_ms=2, message="fixture"))
    assert cli.main(["server", "test", "direct", "--task-json"]) == 1
    report = json.loads(capsys.readouterr().out)
    server = mcp_server.McpServer(isolated, policy=mcp_server.Policy(allow_remote=True))
    other = payload(rpc(server, "test_host", {"host": "direct"}))
    assert report["task"] == other["task"] == {
        "target": ["direct"], "action": "server.test", "error_code": code.replace("_", "-"),
        "status": "failed", "next_step": next_step, "retryable": retryable,
    }
    if code == "slurm-job-required":
        assert "Slurm" in other["message"] and "fixture" not in other["message"]
        assert cli.main(["server", "test", "direct"]) == 1
        assert other["message"] in capsys.readouterr().out


def test_ambiguous_effects_never_recommend_replay_or_leak_output(isolated, monkeypatch, capsys, tmp_path):
    marker = "untrusted-fixture-output"
    monkeypatch.setattr(SSHRunner, "execute", lambda *args, **kw: dict(
        ok=False, alias="direct", returncode=124, error_code="timeout", stdout=marker, stderr=marker))
    assert cli.main(["exec", "direct", "--task-json", "--", "true"]) == 124
    output = capsys.readouterr()
    assert marker not in output.out + output.err
    metadata = json.loads(output.out)["task"]
    assert metadata["next_step"] == "verify-outcome" and not metadata["retryable"]

    def denied(*args, **kwargs):
        raise FileOperationError(marker, "permission_denied")
    monkeypatch.setattr(SSHRunner, "download", denied)
    assert cli.main(["get", "direct:/fixture", str(tmp_path / "copy"), "--task-json"]) == 2
    output = capsys.readouterr()
    assert marker not in output.out + output.err and str(tmp_path) not in output.out
    assert json.loads(output.out)["task"]["next_step"] == "check-permissions"
    for action in ("exec", "file.transfer"):
        for code in ("timeout", "canceled", "ssh-failed", "network-unreachable"):
            record = task_results.task(action, ["direct"], code=code)
            assert not record["retryable"] and record["next_step"] == "verify-outcome"


def test_access_gates_and_unexpected_errors_remain_machine_readable(isolated, monkeypatch, capsys):
    server = mcp_server.McpServer(isolated)
    assert cli.main(["server", "test", "absent", "--task-json"]) == 2
    missing = json.loads(capsys.readouterr().out)
    assert missing["task"]["next_step"] == "select-host"
    denied = rpc(server, "run_command", {"host": "direct", "command": ["true"]})
    assert denied["error"]["data"]["task"]["next_step"] == "request-authorization"
    assert cli.main(["server", "list", "--json"]) == 0
    assert isinstance(json.loads(capsys.readouterr().out), list)

    def unexpected(*args, **kwargs):
        raise RuntimeError("private-fixture-diagnostic")
    monkeypatch.setattr(server.services.hosts, "list", unexpected)
    result = rpc(server, "list_hosts", {})
    assert result["error"]["data"]["task"] == task_results.task("server.list", [], code="operation-failed")
    assert "private-fixture-diagnostic" not in json.dumps(result) + capsys.readouterr().err


def test_task_errors_minimize_unknown_inputs(isolated, capsys):
    server = mcp_server.McpServer(isolated, policy=mcp_server.Policy(allow_remote=True))
    marker = "invalid/fixture?detail"
    for response in (rpc(server, "test_host", {"host": marker}), rpc(server, marker, {})):
        assert "error" in response and marker not in json.dumps(response)
    assert marker not in capsys.readouterr().err


@pytest.mark.parametrize(("message", "code"), [
    ("Host key verification failed", "host-key-untrusted"),
    ("Could not resolve hostname", "dns-failed"),
])
def test_file_errors_keep_the_original_recovery_boundary(message, code):
    assert file_error_code(message, 255) == code
