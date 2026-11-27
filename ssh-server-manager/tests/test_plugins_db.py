from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from ssh_server_manager import portable
from ssh_server_manager.application import ApplicationServices
from ssh_server_manager.db import ConflictError, Database, NotFoundError, SCHEMA_VERSION
from ssh_server_manager.validation import ValidationError


def _sample_manifest(key: str = "local.demo", tier: str = "declarative") -> dict:
    op = {
        "id": "status",
        "title": "Status",
        "description": "",
        "read_only": True,
        "mutating": False,
        "params_schema": {},
        "data_source": {"kind": "local_metadata", "timeout_seconds": 5},
        "transform": {"parser": "raw_text", "view": {"kind": "code", "title": "Status"}}
        if tier == "declarative"
        else None,
    }
    return {
        "api_version": "hoploom.plugin/v1",
        "key": key,
        "name": "Demo Plugin",
        "version": "0.1.0",
        "description": "Demo description",
        "tier": tier,
        "priority": 50,
        "entrypoint": "main.py" if tier == "python_script" else None,
        "python_dependencies": [],
        "import_checks": [],
        "capabilities": [{"kind": "host.service", "match": {}, "operations": [op]}],
    }


def test_schema_eight_upgrades_losslessly_to_schema_nine(tmp_path):
    path = tmp_path / "manager.db"
    # Build a v8 database by creating fresh tables and pinning version 8 without plugin tables.
    db = Database(path)
    server = db.create_server(alias="gpu1", hostname="10.0.0.10", username="alice", tags=["gpu"])
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE server_plugins")
        conn.execute("DROP TABLE plugins")
        conn.execute("PRAGMA user_version = 8")

    upgraded = Database(path)
    with sqlite3.connect(path) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert version == SCHEMA_VERSION == 9
    assert {"plugins", "server_plugins"} <= tables
    assert upgraded.get_server("gpu1")["id"] == server["id"]


def test_plugin_bindings_are_atomic_and_reject_secret_config(tmp_path):
    db = Database(tmp_path / "manager.db")
    one = db.create_server(alias="one", hostname="one.example", username="u")
    two = db.create_server(alias="two", hostname="two.example", username="u")

    plugin = db.create_plugin(
        plugin_key="local.demo",
        name="Demo",
        version="0.1.0",
        tier="declarative",
        origin="workspace",
        lifecycle="active",
        manifest=_sample_manifest("local.demo"),
        server_identifiers=[one["id"]],
    )
    assert [s["alias"] for s in plugin["servers"]] == ["one"]

    with pytest.raises(NotFoundError):
        db.attach_plugin("local.demo", [two["id"], "nonexistent"])
    assert [s["alias"] for s in db.get_plugin("local.demo")["servers"]] == ["one"]

    with pytest.raises(ValidationError, match="secret"):
        db.attach_plugin("local.demo", [two["id"]], config={"api_token": "leak"})

    attached = db.attach_plugin("local.demo", [two["id"]], config={"partition": "gpu"})
    assert [s["alias"] for s in attached["servers"]] == ["one", "two"]
    assert db.get_server_plugin_config("two", "local.demo") == {"partition": "gpu"}

    with pytest.raises(ConflictError, match="attached"):
        db.delete_plugin("local.demo")

    db.delete_server("one")
    db.detach_plugin("local.demo", ["two"])
    removed = db.delete_plugin("local.demo")
    assert removed["plugin_key"] == "local.demo"


def test_draft_expiry_and_pruning(tmp_path):
    db = Database(tmp_path / "manager.db")
    past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="microseconds")
    future = (datetime.now(timezone.utc) + timedelta(days=5)).isoformat(timespec="microseconds")

    db.create_plugin(
        plugin_key="local.old-draft",
        name="Old",
        version="0.1.0",
        tier="declarative",
        origin="draft",
        lifecycle="draft",
        manifest=_sample_manifest("local.old-draft"),
        expires_at=past,
    )
    db.create_plugin(
        plugin_key="local.fresh-draft",
        name="Fresh",
        version="0.1.0",
        tier="declarative",
        origin="draft",
        lifecycle="draft",
        manifest=_sample_manifest("local.fresh-draft"),
        expires_at=future,
    )

    expired = db.expire_stale_drafts()
    assert [item["plugin_key"] for item in expired] == ["local.old-draft"]
    assert db.get_plugin("local.old-draft")["lifecycle"] == "expired"
    assert db.get_plugin("local.fresh-draft")["lifecycle"] == "draft"

    pruned = db.prune_drafts()
    assert [item["plugin_key"] for item in pruned] == ["local.old-draft"]
    with pytest.raises(NotFoundError):
        db.get_plugin("local.old-draft")
    assert db.get_plugin("local.fresh-draft")["plugin_key"] == "local.fresh-draft"


def test_portable_v1_unchanged_and_plugin_bundle_roundtrips_without_auto_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path / "src"))
    monkeypatch.setenv("SSM_PLUGINS_DIR", str(tmp_path / "src-plugins"))
    src_db = Database(tmp_path / "src" / "manager.db")
    src_db.create_server(alias="hpc1", hostname="hpc1.example", username="alice")
    services = ApplicationServices(src_db)

    draft = services.plugins.draft(
        key="local.custom-script",
        name="Custom Script",
        tier="python_script",
        capability="host.service",
    )
    services.plugins.approve(draft["plugin_key"], actor="cli")
    services.plugins.promote(draft["plugin_key"], actor="cli")
    services.plugins.attach("local.custom-script", ["hpc1"], config={"queue": "batch"})

    # Core v1 host export must remain strictly v1 without plugin fields.
    v1_doc = portable.export_document(src_db)
    assert set(v1_doc) == {"format", "version", "hosts"}
    assert "plugins" not in v1_doc["hosts"][0]

    # Plugin bundle export is deterministic.
    b1 = portable.dump_document(portable.export_plugin_bundle(src_db))
    b2 = portable.dump_document(portable.export_plugin_bundle(src_db))
    assert b1 == b2
    loaded = portable.load_plugin_bundle_text(b1)

    # Import onto destination machine: Tier B MUST NOT be auto-approved.
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path / "dst"))
    monkeypatch.setenv("SSM_PLUGINS_DIR", str(tmp_path / "dst-plugins"))
    dst_db = Database(tmp_path / "dst" / "manager.db")
    dst_db.create_server(alias="hpc1", hostname="hpc1.example", username="alice")
    dst_services = ApplicationServices(dst_db)
    dst_services.plugins.sync_builtins()

    res = portable.import_plugin_bundle(loaded, dst_db, apply=True)
    assert res["created"] == ["local.custom-script"]
    imported = dst_services.plugins.get("local.custom-script")
    assert imported["approved_sha256"] is None
    assert imported["status"] == "approval_required"
    assert [s["alias"] for s in imported["servers"]] == ["hpc1"]
    assert dst_db.get_server_plugin_config("hpc1", "local.custom-script") == {"queue": "batch"}
