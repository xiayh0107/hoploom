"""Opt-in login startup for an existing inventory and its heartbeat worker."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import Path
import stat
import sys
from typing import Any, Literal
import uuid

if __name__ == "__main__" and not __package__:
    # Direct launch also supports user-site installs and source checkouts.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "ssh_server_manager"

from pydantic import BaseModel, ConfigDict, Field

from . import audit
from .db import ConflictError, Database
from .heartbeat import HeartbeatService, check_schedule, heartbeat_directory, write_private_json
from .login_items import LoginItem, login_backend
from .paths import ensure_private_dir, original_ssh_config_path
from .runtime import RuntimeLock
from .validation import ValidationError


class _Settings(BaseModel):
    """No defaults for scope or schedule. Never infer 'all' from a partial file."""

    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    backend: Literal["launchd", "systemd", "xdg", "windows-run"]
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    host_ids: list[str] | None = Field(min_length=1)
    interval: int
    timeout: int
    concurrency: int
    original_config: str
    runtime: str | None
    executor: Literal["python", "rust"] | None

    def options(self) -> dict[str, Any]:
        return self.model_dump(include={"host_ids", "interval", "timeout", "concurrency"})


def _load(path: Path) -> _Settings | None:
    try:
        if path.parent.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
            raise ValidationError("The heartbeat startup file is not a regular file.")
        settings = _Settings.model_validate_json(path.read_bytes())
        check_schedule(settings.interval, settings.timeout, settings.concurrency)
        return settings
    except FileNotFoundError:
        return None
    except ValueError:
        raise ValidationError("Invalid heartbeat startup settings. Review the local autostart.json file.") from None


def _command(database: Path) -> list[str]:
    # Resolving the Python symlink would leave the virtual environment.
    python = Path(sys.executable).absolute()
    if os.name == "nt" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    if sys.prefix != sys.base_prefix:
        return [str(python), "-I", "-m", "ssh_server_manager.heartbeat_autostart", str(database)]
    return [str(python), "-E", str(Path(__file__).resolve()), str(database)]


class HeartbeatAutostart:
    def __init__(self, heartbeat: HeartbeatService):
        self.heartbeat = heartbeat
        self.database = heartbeat.database.path.resolve()
        self.path = heartbeat.directory / "autostart.json"

    def _item(self, backend: str, saved: _Settings | None) -> LoginItem:
        if saved and saved.backend != backend and {saved.backend, backend} != {"systemd", "xdg"}:
            raise ValidationError("Heartbeat login settings belong to a different platform.")
        return LoginItem(saved.backend if saved else backend, self.database)

    def status(self) -> dict[str, Any]:
        backend = login_backend()
        result = dict(supported=bool(backend), enabled=False, backend=backend)
        if not backend:
            return result
        try:
            saved = _load(self.path)
            if not saved:
                return result
            item = self._item(backend, saved)
            actual = item.read()
            if actual is None or not item.registered():
                return dict(result, problem="The login item is missing. Turn on startup again to register it.")
            if sha256(actual).hexdigest() != saved.fingerprint:
                raise ConflictError("The login item was changed outside Hoploom. Review your system startup settings.")
            result.update(enabled=True, backend=saved.backend, **saved.options())
            if actual != item.render(_command(self.database)) or saved.backend != backend:
                result["problem"] = "Registered by another installation. Turn startup off and on to use this one."
            return result
        except OSError:
            raise ValidationError("Cannot read the heartbeat login item. Check account permissions.") from None

    def configure(self, *, enabled: bool, identifiers: list[str] | None = None, interval: int = 30,
                  timeout: int = 5, concurrency: int = 4, started_at: str | None = None,
                  actor: str = "cli") -> dict[str, Any]:
        backend = login_backend()
        if not backend:
            raise ValidationError("Heartbeat login startup is unavailable on this system.")
        lock = RuntimeLock(self.path.with_suffix(".lock"))
        try:
            try:
                ensure_private_dir(self.path.parent)
            except RuntimeError:
                raise ValidationError("The heartbeat settings directory must be private and owned by this user.") from None
            if not lock.acquire():
                raise ConflictError("Another heartbeat startup change is in progress. Try again.")
            saved = _load(self.path)
            item = self._item(backend, saved)
            if enabled:
                if started_at is not None:
                    current = self.heartbeat.status()
                    if current.get("started_at") != started_at or current.get("stopping"):
                        raise ConflictError("Heartbeat changed. Refresh before enabling startup.")
                    identifiers = current["host_ids"]
                    interval, timeout, concurrency = current["interval"], current["timeout"], current["concurrency"]
                options = self.heartbeat.settings(identifiers=identifiers, interval=interval, timeout=timeout,
                                                  concurrency=concurrency, ids_only=actor == "web" or started_at is not None)
                self._enable(item, options)
            elif saved:
                item.remove(saved.fingerprint)
                self.path.unlink(missing_ok=True)
            audit.record("heartbeat_autostart", actor=actor, enabled=enabled, backend=item.backend)
            return self.status()
        except OSError:
            raise ValidationError("Could not change the heartbeat login item. Check account permissions.") from None
        finally:
            lock.release()

    def _enable(self, item: LoginItem, options: dict[str, Any]) -> None:
        content = item.render(_command(self.database))
        runtime = os.environ.get("SSM_RUNTIME_DIR")
        executor = os.getenv("HOPLOOM_EXECUTOR")
        if executor not in (None, "rust", "python"):
            raise ValidationError("HOPLOOM_EXECUTOR must be rust or python.")
        settings = _Settings(version=1, backend=item.backend, fingerprint=sha256(content).hexdigest(),
                             original_config=str(original_ssh_config_path()), executor=executor,
                             runtime=str(Path(runtime).expanduser().resolve()) if runtime else None, **options)
        created = item.install(content)
        try:
            write_private_json(self.path, settings.model_dump())
        except OSError:
            if created:
                item.remove(settings.fingerprint)
            raise


def run_at_login(database: Path) -> int:
    """Remain in the foreground for launchd/systemd. A manual worker may already own the lock."""
    if not database.is_absolute() or not database.is_file():
        return 0
    settings = _load(heartbeat_directory(database) / "autostart.json")
    if not settings:
        return 0
    os.environ["SSM_DATA_DIR"] = str(database.parent)
    os.environ["SSM_ORIGINAL_SSH_CONFIG"] = settings.original_config
    if settings.runtime:
        os.environ["SSM_RUNTIME_DIR"] = settings.runtime
    if settings.executor:
        os.environ["HOPLOOM_EXECUTOR"] = settings.executor
    code = HeartbeatService(Database(database)).serve(run_id=uuid.uuid4().hex, actor="autostart", **settings.options())
    return 0 if code == 3 else code


if __name__ == "__main__":
    raise SystemExit(run_at_login(Path(sys.argv[1])) if len(sys.argv) == 2 else 2)
