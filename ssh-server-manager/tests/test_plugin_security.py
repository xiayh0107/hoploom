from __future__ import annotations

import json
import sqlite3
import tarfile
import zipfile
from pathlib import Path

import pytest

from ssh_server_manager import audit
from ssh_server_manager.application import ApplicationServices
from ssh_server_manager.db import Database
from ssh_server_manager.plugin_env import PluginEnvManager
from ssh_server_manager.plugin_manifest import PluginApprovalError, PluginExecutionError


def test_tier_b_draft_verify_approve_tamper_promote_and_env_sanitization(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("SSM_PLUGINS_DIR", str(tmp_path / "plugins"))
    monkeypatch.setenv("SSM_SECRET_SENTINEL", "TOP_SECRET_VALUE_DO_NOT_LEAK")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/fake-agent.sock")

    db = Database(tmp_path / "manager.db")
    db.create_server(alias="node1", hostname="node1.example", username="alice")
    services = ApplicationServices(db)

    script = """
import json, os, sys
payload = json.loads(sys.stdin.read() or "{}")
env_keys = sorted(os.environ.keys())
print(json.dumps({
    "ok": True,
    "summary": "env checked",
    "blocks": [
        {"kind": "key_value", "title": "Env", "items": [
            {"key": "has_sentinel", "value": str("SSM_SECRET_SENTINEL" in os.environ)},
            {"key": "has_agent", "value": str("SSH_AUTH_SOCK" in os.environ)},
            {"key": "host", "value": str((payload.get("host") or {}).get("alias"))},
        ]}
    ],
}))
"""
    manifest_yaml = """
api_version: hoploom.plugin/v1
key: local.env-check
name: Env Check
version: 0.1.0
description: Verify subprocess isolation
tier: python_script
entrypoint: main.py
capabilities:
  - kind: host.service
    operations:
      - id: check
        title: Check env
        read_only: true
        data_source:
          kind: local_metadata
          timeout_seconds: 10
"""
    draft = services.plugins.draft(
        key="local.env-check",
        tier="python_script",
        manifest_yaml=manifest_yaml,
        script_code=script,
    )
    assert draft["origin"] == "draft"
    assert draft["status"] == "approval_required"
    assert draft["approved_sha256"] is None

    # 1. Fail-closed before human approval.
    with pytest.raises(PluginApprovalError) as exc_info:
        services.plugins.invoke("node1", "local.env-check")
    assert exc_info.value.error_code == "approval_required"

    # 2. Verify & approve locks SHA-256.
    verified = services.plugins.verify("local.env-check")
    assert verified["ok"] is True
    approved = services.plugins.approve("local.env-check", expected_sha256=verified["content_sha256"], actor="cli")
    assert approved["approved_sha256"] == verified["content_sha256"]
    assert approved["status"] == "ready"

    # 3. Invoke succeeds and subprocess env has zero Hoploom/SSH secrets.
    res = services.plugins.invoke("node1", "local.env-check")
    assert res["ok"] is True
    kv = {item["key"]: item["value"] for item in res["blocks"][0]["items"]}
    assert kv == {"has_sentinel": "False", "has_agent": "False", "host": "node1"}

    # 4. Tamper with 1 byte -> fail-closed with hash_mismatch!
    script_file = Path(approved["root_path"]) / "main.py"
    script_file.write_text(script + "\n# tampered\n", encoding="utf-8")
    with pytest.raises(PluginApprovalError) as tamper_exc:
        services.plugins.invoke("node1", "local.env-check")
    assert tamper_exc.value.error_code == "hash_mismatch"

    # 5. Re-approve and promote to workspace/.
    reapproved = services.plugins.approve("local.env-check", actor="cli")
    promoted = services.plugins.promote("local.env-check", actor="cli")
    assert promoted["origin"] == "workspace"
    assert promoted["lifecycle"] == "active"
    assert promoted["expires_at"] is None
    assert promoted["approved_sha256"] == reapproved["approved_sha256"]
    assert "workspace" in promoted["root_path"]

    events = [e["event"] for e in audit.read_events(limit=20)]
    assert "plugin_approve" in events
    assert "plugin_promote" in events


def test_tier_b_timeout_kills_process_tree_and_mutating_requires_confirmation(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("SSM_PLUGINS_DIR", str(tmp_path / "plugins"))
    db = Database(tmp_path / "manager.db")
    db.create_server(alias="node1", hostname="node1.example", username="alice")
    services = ApplicationServices(db)

    manifest_yaml = """
api_version: hoploom.plugin/v1
key: local.hang-and-mutate
name: Hang & Mutate
version: 0.1.0
description: Timeout and mutating guard tests
tier: python_script
entrypoint: main.py
capabilities:
  - kind: host.service
    operations:
      - id: hang
        title: Hang
        read_only: true
        data_source:
          kind: local_metadata
          timeout_seconds: 1
      - id: restart
        title: Restart
        read_only: false
        mutating: true
        data_source:
          kind: local_metadata
          timeout_seconds: 5
"""
    script = """
import json, sys, time
payload = json.loads(sys.stdin.read() or "{}")
if payload.get("operation") == "hang":
    time.sleep(30)
print(json.dumps({"ok": True, "summary": "done", "blocks": [{"kind": "notice", "tone": "ok", "message": "restarted"}]}))
"""
    services.plugins.draft(
        key="local.hang-and-mutate",
        tier="python_script",
        manifest_yaml=manifest_yaml,
        script_code=script,
    )
    services.plugins.approve("local.hang-and-mutate", actor="cli")

    with pytest.raises(PluginExecutionError) as timeout_exc:
        services.plugins.invoke("node1", "local.hang-and-mutate", operation_id="hang")
    assert timeout_exc.value.error_code == "timeout"

    with pytest.raises(PluginApprovalError) as mut_exc:
        services.plugins.invoke("node1", "local.hang-and-mutate", operation_id="restart")
    assert mut_exc.value.error_code == "mutating_confirmation_required"

    ok = services.plugins.invoke("node1", "local.hang-and-mutate", operation_id="restart", allow_mutating=True)
    assert ok["ok"] is True


def test_plugin_env_manager_falls_back_from_uv_and_reports_offline_needs_attention(tmp_path, monkeypatch):
    import subprocess
    from ssh_server_manager import plugin_env

    mgr = PluginEnvManager(envs_root=tmp_path / "envs")
    monkeypatch.setattr(plugin_env.shutil, "which", lambda name: None)

    plan = mgr.plan("official.preview-data", ["pyarrow>=15.0"], ["pyarrow"])
    assert plan["ready"] is False
    assert plan["status"] == "installable"
    assert plan["capability"]["toolchain"] == "venv"
    assert any("-m" in step["argv"] and "venv" in step["argv"] for step in plan["steps"])

    def fake_offline_installer(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 1, "", "ERROR: Temporary failure in name resolution while contacting pypi.org"
        )

    monkeypatch.setattr(plugin_env, "run_installer", fake_offline_installer)
    res = mgr.prepare("official.preview-data", ["pyarrow>=15.0"], ["pyarrow"])
    assert res["ok"] is False
    assert res["status"] == "needs_attention"
    assert res["error_code"] == "offline_or_index_unavailable"


def test_official_archive_and_data_plugins_inspect_zip_tar_ipynb_and_sqlite(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("SSM_PLUGINS_DIR", str(tmp_path / "plugins"))
    db = Database(tmp_path / "manager.db")
    db.create_server(alias="data1", hostname="data1.example", username="u")

    # Prepare local sample files served by a fake runner's stage_readonly_file.
    sample_zip = tmp_path / "bundle.zip"
    with zipfile.ZipFile(sample_zip, "w") as zf:
        zf.writestr("README.md", "# hello")
        zf.writestr("src/app.py", "print('ok')\n")

    sample_tar = tmp_path / "logs.tar.gz"
    inner = tmp_path / "inner.txt"
    inner.write_text("line1\nline2\n", encoding="utf-8")
    with tarfile.open(sample_tar, "w:gz") as tf:
        tf.add(inner, arcname="inner.txt")

    sample_ipynb = tmp_path / "analysis.ipynb"
    sample_ipynb.write_text(
        json.dumps(
            {
                "cells": [
                    {"cell_type": "markdown", "source": ["# Experiment\n", "Results below."]},
                    {"cell_type": "code", "source": ["x = 1 + 1\n", "print(x)"]},
                ],
                "metadata": {"kernelspec": {"display_name": "Python 3"}, "language_info": {"name": "python"}},
            }
        ),
        encoding="utf-8",
    )

    sample_sqlite = tmp_path / "metrics.sqlite"
    with sqlite3.connect(sample_sqlite) as conn:
        conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, score REAL)")
        conn.execute("INSERT INTO runs VALUES (1, 0.98), (2, 0.99)")

    files_map = {
        "/srv/bundle.zip": sample_zip,
        "/srv/logs.tar.gz": sample_tar,
        "/srv/analysis.ipynb": sample_ipynb,
        "/srv/metrics.sqlite": sample_sqlite,
    }

    class _StageRunner:
        def stage_readonly_file(self, identifier, remote_path, stage_dir, **kwargs):
            src = files_map[remote_path]
            dest = Path(stage_dir) / src.name
            dest.write_bytes(src.read_bytes())
            return {
                "alias": "data1",
                "remote_path": remote_path,
                "local_path": str(dest),
                "bytes": dest.stat().st_size,
                "metadata": {"path": remote_path, "type": "file", "size": dest.stat().st_size},
            }

    services = ApplicationServices(db, runner_factory=lambda: _StageRunner())

    # Install official.preview-archive (zero extra deps) and test approval gate.
    installed = services.plugins.install_official("official.preview-archive")
    assert installed["status"] == "approval_required"
    with pytest.raises(PluginApprovalError):
        services.plugins.preview_file("data1", "/srv/bundle.zip", plugin_identifier="official.preview-archive")

    services.plugins.approve("official.preview-archive", actor="cli")
    zip_view = services.plugins.preview_file("data1", "/srv/bundle.zip", plugin_identifier="official.preview-archive")
    assert zip_view["ok"] is True
    assert any(b["kind"] == "table" and len(b["rows"]) == 2 for b in zip_view["blocks"])

    tar_view = services.plugins.preview_file("data1", "/srv/logs.tar.gz", plugin_identifier="official.preview-archive")
    assert tar_view["ok"] is True
    assert any(b["kind"] == "table" and b["rows"][0][0] == "inner.txt" for b in tar_view["blocks"])

    # Exercise preview-data main.py directly for stdlib-backed .ipynb and .sqlite formats
    # via a local draft without pyarrow requirement (mirrors isolated env execution).
    data_script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "ssh_server_manager"
        / "official_plugins"
        / "preview-data"
        / "main.py"
    ).read_text(encoding="utf-8")
    services.plugins.draft(
        key="local.data-stdlib",
        tier="python_script",
        capability="file.previewer",
        extensions=[".ipynb", ".sqlite"],
        script_code=data_script,
    )
    services.plugins.approve("local.data-stdlib", actor="cli")
    nb_view = services.plugins.preview_file("data1", "/srv/analysis.ipynb", plugin_identifier="local.data-stdlib")
    assert any(b["kind"] == "markdown" for b in nb_view["blocks"])
    assert any(b["kind"] == "code" and "x = 1 + 1" in b["text"] for b in nb_view["blocks"])

    sql_view = services.plugins.preview_file("data1", "/srv/metrics.sqlite", plugin_identifier="local.data-stdlib")
    assert any(b["kind"] == "table" and b["title"] == "Sample from runs" for b in sql_view["blocks"])
