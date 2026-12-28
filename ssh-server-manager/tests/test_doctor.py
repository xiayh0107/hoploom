from __future__ import annotations

import builtins
import json
from types import SimpleNamespace

import pytest

from ssh_server_manager import cli


@pytest.fixture()
def doctor_environment(tmp_path, monkeypatch):
    """Keep host tools, vault access and local state outside these CLI tests."""
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("SSM_MANAGED_SSH_CONFIG", str(tmp_path / "managed.conf"))
    monkeypatch.setenv("SSM_ORIGINAL_SSH_CONFIG", str(tmp_path / "original.conf"))
    monkeypatch.setattr(cli.shutil, "which", lambda name: str(tmp_path / name))
    monkeypatch.setattr(cli, "ssh_client_version", lambda path: "fixture")
    monkeypatch.setattr(cli, "skill_link_status", lambda: {"ok": True, "linked": 0})
    monkeypatch.setattr(cli, "_tunnel_health", lambda: {"ok": True})
    monkeypatch.setattr(cli, "_audit_health", lambda: {"ok": True})
    monkeypatch.setattr("ssh_server_manager.execution.executor_status", lambda: {"ok": True, "selected": "fixture"})
    monkeypatch.setattr(cli, "get_vault", lambda: SimpleNamespace(diagnose=lambda: {"ok": True}))
    capabilities = {name: {"ok": True} for name in ("mount", "mosh", "geoip")}
    for name, capability in capabilities.items():
        monkeypatch.setattr(cli, f"{name}_capability", lambda item=capability: item.copy())
    return capabilities


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("missing", [(), ("mount",), ("mosh",), ("geoip",), ("mount", "mosh", "geoip")])
def test_doctor_optional_capabilities_only_warn(doctor_environment, capsys, as_json, missing):
    for name in missing:
        doctor_environment[name].update(ok=False, message=f"{name} is unavailable")

    assert cli.main(["doctor", *(["--json"] if as_json else [])]) == 0

    captured = capsys.readouterr()
    assert not captured.err
    if as_json:
        payload = json.loads(captured.out)
    else:
        rows = dict(line.split("=", 1) for line in captured.out.splitlines())
        assert rows.pop("ok") == "True"
        payload = {name: json.loads(value) for name, value in rows.items()}
        payload["ok"] = True
    assert payload["ok"] is True
    assert [step["command"] for step in payload["next_steps"]] == [["hoploom", "ui"]]
    for name in doctor_environment:
        assert payload[name]["ok"] is (name not in missing)
        assert payload[name]["required"] is False
        if name in missing:
            assert payload[name]["dependency_plan"] == [
                "hoploom", "deps", "plan", "--feature", name, "--json"
            ]
    assert payload["warnings"] == [
        {"check": name, "message": f"{name} is unavailable"} for name in missing
    ]


@pytest.mark.parametrize("missing", ["ssh", "sftp", "ssh_keygen", "vault", "tunnels", "audit", "fastapi"])
def test_doctor_required_failures_still_fail(doctor_environment, monkeypatch, capsys, missing):
    # A required failure must remain fatal even with optional warnings present.
    for name, capability in doctor_environment.items():
        capability.update(ok=False, message=f"{name} is unavailable")
    if missing in {"ssh", "sftp", "ssh_keygen"}:
        monkeypatch.setattr(cli.shutil, "which", lambda name: None if name == missing.replace("_", "-") else name)
    elif missing == "vault":
        def unavailable_vault():
            raise cli.VaultError("fixture vault is unavailable")

        monkeypatch.setattr(cli, "get_vault", unavailable_vault)
    elif missing in {"tunnels", "audit"}:
        monkeypatch.setattr(cli, "_tunnel_health" if missing == "tunnels" else "_audit_health",
                            lambda: {"ok": False, "message": "fixture storage is not writable"})
    else:
        def missing_dependency(name, *args, **kwargs):
            if name == missing:
                raise ImportError(name)
            return builtins.__import__(name, *args, **kwargs)

        monkeypatch.setattr(cli, "__import__", missing_dependency, raising=False)

    assert cli.main(["doctor", "--json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload[missing]["ok"] is False
    assert [step["check"] for step in payload["next_steps"]] == [missing]
    step = payload["next_steps"][0]
    assert step["guide"].startswith("docs/") and step["action"]
    assert step["command"] == payload[missing].get("dependency_plan", ["hoploom", "doctor"])
    if missing in {"ssh", "sftp", "ssh_keygen", "fastapi"}:
        assert payload[missing]["dependency_plan"] == [
            "hoploom", "deps", "plan", "--feature", "core", "--json"
        ]
    assert {warning["check"] for warning in payload["warnings"]} == set(doctor_environment)
