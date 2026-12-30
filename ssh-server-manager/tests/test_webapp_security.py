"""Security gates that host-list/detail UI changes must preserve."""
from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")
from fastapi.testclient import TestClient

from ssh_server_manager import webapp
from ssh_server_manager.db import Database
from ssh_server_manager.webapp import SESSION_COOKIE, create_app


ORIGIN = "http://localhost:8765"


@pytest.fixture
def secured_app(tmp_path, monkeypatch):
    database = Database(tmp_path / "manager.db")
    database.create_server(alias="demo", hostname="demo.example.invalid", username="demo")
    monkeypatch.setenv("SSM_MANAGED_SSH_CONFIG", str(tmp_path / "managed.conf"))
    monkeypatch.setenv("SSM_ORIGINAL_SSH_CONFIG", str(tmp_path / "missing-config"))
    def deny_runner(*args, **kwargs):
        raise AssertionError("unauthorized host action reached the SSH runner")

    monkeypatch.setattr(webapp, "SSHRunner", deny_runner)
    app = create_app(database, launch_token="test-only-launch", port=8765)
    return app, database


@pytest.mark.parametrize("path", ["/", "/assets/app.js", "/api/bootstrap", "/api/servers/demo/paths", "/api/servers/demo/files"])
def test_host_ui_reads_require_browser_session(secured_app, path):
    app, _database = secured_app
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get(path).status_code == 401


def test_launch_token_is_single_use_and_session_is_private(secured_app):
    app, _database = secured_app
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/?token=incorrect").status_code == 401
        response = client.get("/?token=test-only-launch")
        assert response.status_code == 200
        cookie = response.headers["set-cookie"].lower()
        assert f"{SESSION_COOKIE}=" in cookie
        assert "httponly" in cookie
        assert "samesite=strict" in cookie
        assert "test-only-launch" not in response.text
        assert client.get("/").status_code == 200
        bootstrap = client.get("/api/bootstrap")
        assert bootstrap.headers["cache-control"] == "no-store"
        assert bootstrap.headers["x-frame-options"] == "DENY"
        assert bootstrap.headers["referrer-policy"] == "no-referrer"
        assert "frame-ancestors 'none'" in bootstrap.headers["content-security-policy"]
        client.cookies.clear()
        assert client.get("/?token=test-only-launch").status_code == 401
        assert client.get("/api/bootstrap").status_code == 401


@pytest.mark.parametrize("headers, expected", [
    ({"Host": "attacker.example"}, 400),
    ({"Origin": "https://attacker.example"}, 403),
    ({"Origin": "http://localhost:8766"}, 403),
    ({"Origin": "null"}, 403),
])
def test_host_ui_rejects_foreign_host_and_origin(secured_app, headers, expected):
    app, _database = secured_app
    with TestClient(app, base_url=ORIGIN) as client:
        client.get("/?token=test-only-launch")
        assert client.get("/api/bootstrap", headers=headers).status_code == expected


@pytest.mark.parametrize("method,path,payload", [
    ("POST", "/api/servers", {"alias": "new", "hostname": "new.example.invalid", "username": "demo"}),
    ("PUT", "/api/servers/demo", {"notes": "changed"}),
    ("DELETE", "/api/servers/demo", None),
    ("POST", "/api/servers/demo/test", None),
    ("POST", "/api/servers/demo/diagnose", None),
    ("POST", "/api/servers/demo/notes", {"mode": "set", "text": "changed"}),
    ("POST", "/api/servers/demo/paths", {"label": "App", "path": "/srv/app"}),
    ("POST", "/api/servers/demo/download", {"path": "/srv/app/file"}),
])
def test_host_actions_require_valid_csrf_and_origin(secured_app, method, path, payload):
    app, database = secured_app
    with TestClient(app, base_url=ORIGIN) as client:
        client.get("/?token=test-only-launch")
        csrf = client.get("/api/bootstrap").json()["csrf"]
        for headers in (
            {"Origin": ORIGIN},
            {"Origin": ORIGIN, "X-CSRF-Token": "incorrect"},
            {"Origin": "https://attacker.example", "X-CSRF-Token": csrf},
        ):
            response = client.request(method, path, headers=headers, json=payload)
            assert response.status_code == 403
        assert database.get_server("demo")["notes"] == ""
        assert len(database.list_servers()) == 1
        assert database.list_server_paths("demo") == []

def test_web_cannot_exchange_desktop_header(secured_app):
    app, _ = secured_app
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/", headers={"X-Hoploom-Launch": app.state.web.launch_token}).status_code == 401


def test_desktop_launch_is_header_only_exact_origin_and_single_use(secured_app):
    import secrets

    _, db = secured_app
    key = secrets.token_hex(32)
    app = create_app(db, launch_token=key, port=8765, desktop=True)
    origin = "http://127.0.0.1:8765"
    with TestClient(app, base_url=origin) as client:
        assert client.get("/").status_code == 401
        assert client.get("/", params={"token": key}).status_code == 401
        headers = {"X-Hoploom-Launch": key}
        assert client.get("/", headers={**headers, "Host": "localhost:8765"}).status_code == 400
        assert client.get("/", headers={**headers, "Host": "127.0.0.1:8766"}).status_code == 400
        assert client.get("/", headers={**headers, "Origin": ORIGIN}).status_code == 403
        assert client.get("/api/v1/runtime").status_code == 401
        response = client.get("/", headers=headers)
        assert response.status_code == 200 and key not in response.text
        assert "httponly" in response.headers["set-cookie"].lower()
        assert "samesite=strict" in response.headers["set-cookie"].lower()
        runtime = client.get("/api/v1/runtime").json()
        assert runtime["shell"] == "desktop" and runtime["capabilities"]["native_window"]
        assert not runtime["auth"]["webauthn_available"]
        path = "/api/v1/auth/passkey/register/options"
        assert client.post(path).status_code == 403
        csrf = {"X-CSRF-Token": runtime["csrf"], "Origin": origin}
        denied = client.post(path, headers=csrf)
        assert denied.status_code == 400 and "Passkeys unavailable" in denied.json()["message"]
        assert client.get("/api/v1/hosts", headers={"Origin": ORIGIN}).status_code == 403
        assert client.get("/api/v1/hosts", headers={"Origin": origin}).status_code == 200
        client.cookies.clear()
        assert client.get("/", headers=headers).status_code == 401
