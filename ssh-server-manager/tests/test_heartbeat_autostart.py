"""Exercise the real login command with an empty inventory and isolated OS stores."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from ssh_server_manager import audit, heartbeat_autostart as startup
from ssh_server_manager.cli import main
from ssh_server_manager.db import ConflictError, Database
from ssh_server_manager.heartbeat import HeartbeatService
from ssh_server_manager.login_items import LoginItem
from ssh_server_manager.validation import ValidationError


@pytest.fixture
def login(tmp_path, monkeypatch):
    home = tmp_path / "temporary account"
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    for key in ("DATA_DIR", "RUNTIME_DIR", "MANAGED_SSH_CONFIG", "ORIGINAL_SSH_CONFIG"):
        monkeypatch.setenv("SSM_" + key, str(home / key))
    monkeypatch.setenv("HOPLOOM_EXECUTOR", "python")
    monkeypatch.setattr(startup, "login_backend", lambda: "launchd")
    assert Path.home() == home
    return startup.HeartbeatAutostart(HeartbeatService(Database()))


def test_cli_login_settings_are_private_scoped_and_independent(login, monkeypatch, capsys):
    def cli(*args, code=0):
        assert main(["heartbeat", "autostart", *args, "--json"]) == code
        return json.loads(capsys.readouterr().out)

    def denied(*_args, **_kwargs):
        pytest.fail("configuring login startup must not launch a process or make a connection")

    monkeypatch.setattr("subprocess.Popen", denied)
    monkeypatch.setattr("socket.getaddrinfo", denied)
    database = login.heartbeat.database
    target = database.create_server(alias="selected-host", hostname="example.invalid", username="fixture")
    assert not cli("status")["enabled"]
    assert not login.path.parent.exists()
    assert not cli("enable", "--interval", "8", "--timeout", "9", code=2)["ok"]
    assert not cli("enable", "--host", "missing", code=2)["ok"]
    assert not login.path.exists()
    args = ("enable", "--host", target["alias"], "--interval", "43", "--timeout", "9", "--concurrency", "2")
    saved = cli(*args)
    assert saved == cli("status") == cli(*args)
    assert saved["host_ids"] == [target["id"]] and saved["interval"] == 43
    item = LoginItem("launchd", login.database)
    assert plistlib.loads(item.read()) == dict(Label=item.name, ProgramArguments=startup._command(login.database),
                                              RunAtLoad=True)
    assert target["id"] not in item.read().decode()
    assert "selected-host" not in login.path.read_text() and "example.invalid" not in login.path.read_text()
    if os.name != "nt":
        assert all(path.stat().st_mode & 0o077 == 0 for path in (login.path, item.path))
    assert not login.heartbeat.status()["running"]
    database.update_server(target["id"], alias="renamed")
    assert cli("status")["host_ids"] == [target["id"]]
    database.delete_server("renamed")
    database.create_server(alias="selected-host", hostname="example.invalid", username="fixture")
    calls = []
    monkeypatch.setattr(HeartbeatService, "serve", lambda self, **kwargs: calls.append(kwargs) or 0)
    assert startup.run_at_login(login.database) == 0
    assert calls[0]["host_ids"] == [target["id"]] and calls[0]["actor"] == "autostart"
    assert calls[0]["timeout"] == 9 and calls[0]["concurrency"] == 2
    assert not cli("disable")["enabled"] and not cli("disable")["enabled"]
    assert not item.path.exists() and not login.path.exists()
    assert startup.run_at_login(login.database) == 0 and len(calls) == 1
    assert audit.read_events(events=["heartbeat_autostart"])[0]["enabled"] is False


def test_real_login_command_is_single_instance_and_honors_manual_stop(login):
    # No hosts: run the exact registered argv without touching any SSH server.
    assert login.configure(enabled=True)["host_ids"] is None
    command = plistlib.loads(LoginItem("launchd", login.database).read())["ProgramArguments"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SSM_", "HOPLOOM_"))}
    child = subprocess.Popen(command, cwd=login.database.parent, env=env, stdin=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 12
        while not login.heartbeat.status()["running"] and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        assert login.heartbeat.status()["pid"] == child.pid
        assert subprocess.run(command, env=env, timeout=10).returncode == 0
        assert login.heartbeat.status()["pid"] == child.pid
        assert not login.configure(enabled=False)["enabled"]
        assert login.heartbeat.status()["pid"] == child.pid
        assert not login.heartbeat.stop()["running"]
        assert child.wait(timeout=8) == 0
        assert subprocess.run(command, env=env, timeout=10).returncode == 0
        assert not login.heartbeat.status()["running"]
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


@pytest.mark.parametrize("backend", ["systemd", "xdg"])
def test_linux_registration_and_literal_paths(login, backend, monkeypatch):
    if backend == "systemd" and os.name == "nt":
        pytest.skip("systemd user symlinks require POSIX")
    monkeypatch.setattr(startup, "login_backend", lambda: backend)
    monkeypatch.setattr(startup, "_command", lambda db: ["/a b/python", "-I", '/data/%i/$HOME/a"b'])
    item = LoginItem(backend, login.database)
    assert login.configure(enabled=True)["enabled"]
    assert login.status()["backend"] == backend
    text = item.read().decode()
    if backend == "systemd":
        assert 'ExecStart=:"/a b/python" "-I" "/data/%%i/$HOME/a\\"b"' in text
        assert "WantedBy=default.target" in text and "Restart=no" in text
        assert item.link.is_symlink() and item.link.resolve() == item.path.resolve()
        item.link.unlink()
        assert not login.status()["enabled"]
        assert login.configure(enabled=True)["enabled"]
    else:
        assert "Type=Application" in text and "Terminal=false" in text
        assert 'Exec="/a b/python" "-I" "/data/%%i/\\\\$HOME/a\\\\"b"' in text
    assert not login.configure(enabled=False)["enabled"]
    assert not item.path.exists()
    assert item.link is None or not item.link.is_symlink()


def test_windows_run_is_per_user_and_preserves_other_values(login, monkeypatch):
    values = {"other": ("unrelated", 1)}

    def open_key(hive, path, *_args):
        assert hive == "user" and path == r"Software\Microsoft\Windows\CurrentVersion\Run"
        return nullcontext(values)

    def read_value(key, name):
        if name not in key:
            raise FileNotFoundError
        return key[name]

    registry = SimpleNamespace(
        OpenKey=open_key, CreateKeyEx=open_key, HKEY_CURRENT_USER="user", KEY_SET_VALUE=2, REG_SZ=1,
        QueryValueEx=read_value, DeleteValue=lambda key, name: key.pop(name),
        SetValueEx=lambda key, name, _, kind, value: key.update({name: (value, kind)}),
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(startup, "login_backend", lambda: "windows-run")
    argv = [r"C:\Program Files\Hoploom\pythonw.exe", "-I", "-m", "ssh_server_manager.heartbeat_autostart",
            r"C:\User Data\manager.db"]
    monkeypatch.setattr(startup, "_command", lambda path: argv)
    item = LoginItem("windows-run", login.database)
    assert login.configure(enabled=True)["enabled"]
    assert values[item.name] == (subprocess.list2cmdline(argv), 1)
    assert not login.configure(enabled=False)["enabled"]
    assert values == {"other": ("unrelated", 1)}
    with pytest.raises(ValidationError, match="260"):
        item.render(["a" * 261])


def test_broken_or_unrelated_registration_is_never_overwritten(login, monkeypatch):
    item = LoginItem("launchd", login.database)
    login.configure(enabled=True)
    item.path.unlink()
    assert not login.status()["enabled"] and login.status()["problem"]
    item.path.write_bytes(b"not ours")
    for enabled in (False, True):
        with pytest.raises(ConflictError):
            login.configure(enabled=enabled)
    assert item.path.read_bytes() == b"not ours"
    item.path.unlink()
    if os.name != "nt":
        item.path.symlink_to(login.database)
        with pytest.raises(ConflictError):
            login.configure(enabled=False)
        item.path.unlink()
    login.configure(enabled=False)

    def denied(*_args):
        raise PermissionError

    monkeypatch.setattr(startup, "write_private_json", denied)
    with pytest.raises(ValidationError, match="permissions"):
        login.configure(enabled=True)
    assert not item.path.exists() and not login.path.exists()


def test_damaged_settings_never_imply_all_hosts_or_create_a_database(login, monkeypatch):
    login.configure(enabled=True)
    settings = json.loads(login.path.read_text())
    del settings["host_ids"]
    login.path.write_text(json.dumps(settings))
    with pytest.raises(ValidationError):
        startup.run_at_login(login.database)
    missing = login.database.with_name("removed.db")
    assert startup.run_at_login(missing) == 0 and not missing.exists()
    monkeypatch.setattr(startup, "login_backend", lambda: None)
    assert not login.status()["supported"]
    with pytest.raises(ValidationError):
        login.configure(enabled=True)
