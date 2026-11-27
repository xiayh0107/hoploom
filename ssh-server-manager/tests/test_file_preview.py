from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")
from fastapi.testclient import TestClient

from ssh_server_manager import cli, webapp
from ssh_server_manager.db import Database
from ssh_server_manager.paths import plugin_stage_dir
from ssh_server_manager.ssh_runner import FileOperationError, SSHRunner


ORIGIN = "http://localhost:8765"


def _sample_png() -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", 3, 2, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\x00\xff\x00" * 3 for _ in range(2))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def test_read_file_slice_prefers_verified_probe_and_falls_back_on_namespace_mismatch(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    db = Database(tmp_path / "manager.db")
    db.create_server(alias="web1", hostname="web1.example", username="u")
    runner = SSHRunner(db)

    payload = b"hello world\nsecond line\n"
    sftp_meta = {"path": "/srv/app.log", "name": "app.log", "type": "file", "size": len(payload), "uid": 1000, "gid": 1000}
    monkeypatch.setattr(runner, "stat_file", lambda *a, **k: sftp_meta)

    # 1. Matching probe succeeds via remote_slice channel without touching SFTP download.
    monkeypatch.setattr(
        runner,
        "_remote_file_slice_probe",
        lambda *a, **k: {"ok": True, "type": "file", "size": len(payload), "uid": 1000, "gid": 1000, "offset": 0, "truncated": False, "data": payload},
    )
    res = runner.read_file_slice("web1", "/srv/app.log", mode="head", max_bytes=1024)
    assert res["channel"] == "remote_slice"
    assert res["data"] == payload

    # 2. Namespace mismatch (probe reports different size/uid) discards probe and falls back to bounded SFTP staging.
    monkeypatch.setattr(
        runner,
        "_remote_file_slice_probe",
        lambda *a, **k: {"ok": True, "type": "file", "size": 9999, "uid": 0, "gid": 0, "offset": 0, "truncated": False, "data": b"WRONG"},
    )

    def fake_download(identifier, remote, destination, **kwargs):
        Path(destination).write_bytes(payload)
        return {"alias": "web1", "direction": "download", "remote_path": remote, "local_path": str(destination), "bytes": len(payload), "latency_ms": 2}

    monkeypatch.setattr(runner, "download", fake_download)
    fallback = runner.read_file_slice("web1", "/srv/app.log", mode="tail", max_bytes=12, stage_limit=1024)
    assert fallback["channel"] == "sftp_stage_fallback"
    assert fallback["data"] == b"second line\n"
    assert fallback["truncated"] is True
    # Temp stage directory was cleaned unconditionally.
    assert list(plugin_stage_dir().iterdir()) == []


def test_read_file_slice_sftp_only_large_file_fails_explicitly_without_download(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    db = Database(tmp_path / "manager.db")
    db.create_server(alias="sftpbox", hostname="sftp.example", username="u")
    runner = SSHRunner(db)

    big_meta = {"path": "/data/huge.log", "name": "huge.log", "type": "file", "size": 50 * 1024 * 1024, "uid": None, "gid": None}
    monkeypatch.setattr(runner, "stat_file", lambda *a, **k: big_meta)
    monkeypatch.setattr(runner, "_remote_file_slice_probe", lambda *a, **k: None)

    def forbid_download(*a, **k):
        raise AssertionError("SFTP-only oversized file must never trigger full download")

    monkeypatch.setattr(runner, "download", forbid_download)

    with pytest.raises(FileOperationError) as exc_info:
        runner.read_file_slice("sftpbox", "/data/huge.log", mode="head", max_bytes=4096, stage_limit=10 * 1024 * 1024)
    assert exc_info.value.error_code == "range_unsupported_on_sftp_only_host"


def test_http_plugin_and_file_preview_endpoints_enforce_csrf_csp_and_error_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("SSM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SSM_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("SSM_PLUGINS_DIR", str(tmp_path / "plugins"))
    monkeypatch.setenv("SSM_MANAGED_SSH_CONFIG", str(tmp_path / "managed.conf"))
    monkeypatch.setenv("SSM_ORIGINAL_SSH_CONFIG", str(tmp_path / "missing"))

    db = Database(tmp_path / "manager.db")
    host = db.create_server(alias="web1", hostname="web1.example", username="demo", tags=["webui"])

    png_bytes = _sample_png()

    class _MockRunner:
        def __init__(self, _db):
            pass

        def close(self) -> None:
            pass

        def read_file_slice(self, identifier, remote_path, **kwargs):
            if remote_path.endswith("huge.log"):
                raise FileOperationError("too big for sftp-only", "range_unsupported_on_sftp_only_host")
            full = b"# Title\nhello from server\nsecond chunk payload\n"
            req_offset = int(kwargs.get("offset") or 0)
            req_max = int(kwargs.get("max_bytes") or len(full))
            chunk = full[req_offset : req_offset + req_max]
            return {
                "data": chunk,
                "offset": req_offset,
                "truncated": req_offset + len(chunk) < len(full) or req_offset > 0,
                "metadata": {"path": remote_path, "type": "file", "size": len(full)},
                "channel": "remote_slice",
                "notice": None,
            }

        def stage_readonly_file(self, identifier, remote_path, stage_dir, **kwargs):
            if remote_path.endswith("giant.png"):
                raise FileOperationError("file exceeds limit", "too_large")
            dest = Path(stage_dir) / "chart.png"
            dest.write_bytes(png_bytes)
            return {
                "alias": "web1",
                "remote_path": remote_path,
                "local_path": str(dest),
                "bytes": len(png_bytes),
                "metadata": {"path": remote_path, "type": "file", "size": len(png_bytes)},
            }

    monkeypatch.setattr(webapp, "SSHRunner", _MockRunner)
    app = webapp.create_app(db, launch_token="preview-token", port=8765)

    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/v1/plugins").status_code == 401
        res = client.get("/?token=preview-token")
        assert res.status_code == 200
        assert "blob:" in res.headers["content-security-policy"]

        csrf = client.get("/api/v1/runtime").json()["csrf"]
        headers = {"Origin": ORIGIN, "X-CSRF-Token": csrf}

        # CSRF required on preview & plugin mutations.
        assert client.post(f"/api/v1/hosts/{host['id']}/files/preview", headers={"Origin": ORIGIN}, json={"path": "/srv/readme.md"}).status_code == 403
        assert client.post("/api/v1/plugins/discover", headers={"Origin": ORIGIN}).status_code == 403

        # List plugins & attach webui tunnel plugin to host.
        plugins = client.get("/api/v1/plugins").json()
        assert len(plugins) >= 7
        put_res = client.put(f"/api/v1/hosts/{host['id']}/plugins", headers=headers, json={"plugin_ids": ["official.service-webui-tunnel"]})
        assert put_res.status_code == 200
        assert [p["plugin_key"] for p in put_res.json()] == ["official.service-webui-tunnel"]

        # Workspace now carries bound plugins without contacting SSH.
        ws = client.get(f"/api/v1/hosts/{host['id']}/workspace").json()
        assert [p["plugin_key"] for p in ws["plugins"]] == ["official.service-webui-tunnel"]

        # Invoke local_metadata plugin.
        inv = client.post(f"/api/v1/hosts/{host['id']}/plugins/official.service-webui-tunnel/invoke", headers=headers, json={})
        assert inv.status_code == 200
        assert inv.json()["ok"] is True

        # Text/Markdown file preview + explicit byte-range paging.
        md = client.post(f"/api/v1/hosts/{host['id']}/files/preview", headers=headers, json={"path": "/srv/readme.md"})
        assert md.status_code == 200
        md_body = md.json()
        assert md_body["plugin_key"] == "official.preview-text"
        assert md_body["offset"] == 0
        assert md_body["read_bytes"] == 47
        assert md_body["total_bytes"] == 47
        assert md_body["channel"] == "remote_slice"
        assert any(b["kind"] == "markdown" for b in md_body["blocks"])

        paged = client.post(
            f"/api/v1/hosts/{host['id']}/files/preview",
            headers=headers,
            json={"path": "/srv/readme.md", "offset": 26, "max_bytes": 21},
        )
        assert paged.status_code == 200
        paged_body = paged.json()
        assert paged_body["offset"] == 26
        assert paged_body["read_bytes"] == 21
        assert paged_body["total_bytes"] == 47
        assert any(b["kind"] == "code" and "second chunk payload" in b["text"] for b in paged_body["blocks"])

        # Media PNG preview via read-only staging.
        img = client.post(f"/api/v1/hosts/{host['id']}/files/preview", headers=headers, json={"path": "/srv/chart.png"})
        assert img.status_code == 200
        assert img.json()["plugin_key"] == "official.preview-media"
        assert any(b["kind"] == "media" and b["media_type"] == "image/png" for b in img.json()["blocks"])

        # Oversized media returns 413 too_large; SFTP-only huge slice returns 422.
        too_big = client.post(f"/api/v1/hosts/{host['id']}/files/preview", headers=headers, json={"path": "/srv/giant.png"})
        assert too_big.status_code == 413
        assert too_big.json()["error_code"] == "too_large"

        sftp_only = client.post(f"/api/v1/hosts/{host['id']}/files/preview", headers=headers, json={"path": "/srv/huge.log"})
        assert sftp_only.status_code == 422
        assert sftp_only.json()["error_code"] == "range_unsupported_on_sftp_only_host"

        # Install official Tier B archive plugin -> unapproved invoke returns 409, then approve succeeds.
        inst = client.post("/api/v1/plugins/install", headers=headers, json={"plugin_key": "official.preview-archive"})
        assert inst.status_code == 201
        unapproved = client.post(
            f"/api/v1/hosts/{host['id']}/files/preview",
            headers=headers,
            json={"path": "/srv/test.zip", "plugin_key": "official.preview-archive"},
        )
        assert unapproved.status_code == 409
        assert unapproved.json()["error_code"] == "approval_required"

        app_res = client.post("/api/v1/plugins/official.preview-archive/approve", headers=headers, json={})
        assert app_res.status_code == 200
        assert app_res.json()["status"] == "ready"
