"""Explicit, inventory-scoped SSH monitoring. Reading status never starts a worker."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Iterator, TypeVar
import uuid

from . import audit, heartbeat_alerts, heartbeat_policies
from .db import ConflictError, Database, DatabaseError, NotFoundError, utc_now
from .heartbeat_notifications import watch_notifications
from .host_metadata import availability
from .operations import CancellationToken, OperationCancelled, OperationError
from .paths import ensure_private_dir, original_ssh_config_path, runtime_dir
from .request_config import OWNED_PREFIX
from .runtime import RuntimeLock
from .ssh_config import SSHConfigError, render_config
from .ssh_runner import SSHError, SSHRunner
from .validation import ValidationError


# Apply this policy before any user Include, including on ProxyJump helpers.
_POLICY = OWNED_PREFIX + b"""Host *
  StrictHostKeyChecking yes
  NumberOfPasswordPrompts 1
  ConnectionAttempts 1
  ClearAllForwardings yes
  PermitLocalCommand no
  ForwardAgent no
  ForwardX11 no
  UpdateHostKeys no
  RequestTTY no

"""
_PAUSE = {"authentication-failed", "host-key-untrusted"}
_LOCAL_ERRORS = (OSError, sqlite3.Error, DatabaseError, SSHError, SSHConfigError, OperationError, ValidationError)
_T = TypeVar("_T")


def heartbeat_directory(database: Path) -> Path:
    return database.parent / ("." + database.name + ".heartbeat")


def _retry_windows_sharing(action: Callable[[], _T], *, retry_missing: bool = False) -> _T:
    # A reader may briefly hold status.json without delete sharing. Keep
    # replacement atomic and let persistent permissions errors propagate.
    transient = (2, 5, 32, 33) if retry_missing else (5, 32, 33)
    for delay in (0.005, 0.01, 0.02, 0.04, 0.08, 0.16):
        try:
            return action()
        except OSError as exc:
            # CRT file opens can report only errno, without a Win32 code.
            code = getattr(exc, "winerror", None)
            crt_conflict = os.name == "nt" and code is None and (
                isinstance(exc, PermissionError) or (retry_missing and isinstance(exc, FileNotFoundError))
            )
            if code not in transient and not crt_conflict:
                raise
            time.sleep(delay)
    return action()


def write_private_json(target: Path, value: dict[str, Any]) -> None:
    descriptor, path = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
        _retry_windows_sharing(lambda: os.replace(path, target))
    finally:
        Path(path).unlink(missing_ok=True)


def check_schedule(interval: int, timeout: int, concurrency: int) -> None:
    if (any(type(value) is not int for value in (interval, timeout, concurrency))
            or not 5 <= interval <= 240 or not 1 <= timeout <= min(30, interval) or not 1 <= concurrency <= 4):
        raise ValidationError("Use a 5–240 second interval, a 1–30 second timeout no longer than "
                              "the interval, and 1–4 concurrent checks.")


class HeartbeatSchedule:
    """Independent monotonic deadlines. The service's authorized scope stays fixed."""

    def __init__(self, interval: int, host_ids: list[str] | None):
        self.interval = interval
        self.selected = set(host_ids) if host_ids is not None else None
        self.started: dict[str, float] = {}
        self.next_at = 0.0
        self.revision = ""

    def due(self, connection: sqlite3.Connection, now: float) -> dict[str, int] | None:
        revision = heartbeat_policies.revision(connection)
        if self.revision == revision and now < self.next_at:
            return None
        self.revision = revision
        overrides = heartbeat_policies.all_overrides(connection)
        ids = {row[0] for row in connection.execute("SELECT id FROM servers")}
        if self.selected is not None:
            ids.intersection_update(self.selected)
        self.started = {key: stamp for key, stamp in self.started.items() if key in ids}
        # Rediscover newly registered hosts at least once per default interval.
        self.next_at = now + self.interval
        due = {}
        for host_id in ids:
            interval = overrides.get(host_id, {}).get("interval", self.interval)
            if host_id not in self.started or now >= self.started[host_id] + interval:
                due[host_id] = interval
                self.started[host_id] = now
            self.next_at = min(self.next_at, self.started[host_id] + interval)
        return due if due or not ids else None


class HeartbeatService:
    """One detached worker per database. Never send a signal to a recorded PID."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.directory = heartbeat_directory(database.path.resolve())
        self.lock = RuntimeLock(self.directory / "service.lock")
        self.state_path = self.directory / "status.json"

    @contextmanager
    def _status_access(self) -> Iterator[None]:
        # Windows readers can deny replacement while a file is open. Keep
        # this short I/O lock separate from the worker's lifetime lock so
        # CLI and Web readers never race publication or shutdown.
        if os.name != "nt":
            yield
            return
        guard = RuntimeLock(self.directory / "status.lock")
        deadline = time.monotonic() + 1
        while not guard.acquire():
            if time.monotonic() >= deadline:
                raise TimeoutError("Heartbeat status file is busy.")
            time.sleep(0.002)
        try:
            yield
        finally:
            guard.release()

    def _state(self) -> dict[str, Any] | None:
        # The status path can briefly be missing during a Windows replacement.
        # On every retry check that a worker still owns the lock. A record
        # left behind by a worker that exited during the wait is stale.
        try:
            return _retry_windows_sharing(self._read_locked_state, retry_missing=True)
        except (OSError, ValueError):
            return None

    def _read_locked_state(self) -> dict[str, Any] | None:
        # Unlike status.json the lock file is never replaced while running.
        if not self.lock.path.is_file():
            return None
        # A dead worker can leave a record but cannot retain the kernel lock.
        with self._status_access():
            lock = RuntimeLock(self.lock.path)
            if lock.acquire():
                lock.release()
                return None
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or uuid.UUID(str(state.get("run_id"))).hex != state["run_id"]:
            return None
        return state

    def _publish(self, state: dict[str, Any]) -> None:
        with self._status_access():
            write_private_json(self.state_path, state)

    def _stop_path(self, run_id: str) -> Path:
        return self.directory / ("stop-" + run_id)

    def status(self) -> dict[str, Any]:
        state = self._state()
        if not state:
            return {"running": False}
        state["stopping"] = self._stop_path(state.pop("run_id")).exists()
        return state

    def snapshot(self, since: str = "", policy_cursor: str = "") -> dict[str, Any]:
        count, rows, settings = self.database.heartbeat_changes(since, policy_cursor)
        return {
            "service": self.status(),
            **settings,
            "host_count": count,
            "changes": [{**row, **availability(row)} for row in rows],
            "cursor": rows[-1]["last_test_at"] if rows else since,
        }

    def alerts(self) -> dict[str, Any]:
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN")
            return heartbeat_alerts.feed(connection)

    def configure_alerts(self, *, enabled: bool, failure_threshold: int | None = None, desktop_enabled: bool = False,
                         actor: str = "cli") -> dict[str, Any]:
        with self.database.transaction() as connection:
            result = heartbeat_alerts.configure(connection, utc_now(), enabled=enabled,
                                                failure_threshold=failure_threshold, desktop_enabled=desktop_enabled)
        audit.record("heartbeat_alerts", actor=actor, **result["settings"])
        return result

    def configure_hosts(self, host_ids: list[str], changes: dict[str, Any], *, policy_cursor: str | None = None,
                        actor: str = "cli") -> dict[str, Any]:
        if not 1 <= len(host_ids) <= 64 or len(set(host_ids)) != len(host_ids):
            raise ValidationError("Select 1–64 distinct hosts.")
        with self.database.transaction() as connection:
            if policy_cursor is not None and policy_cursor != heartbeat_policies.revision(connection):
                raise ConflictError("Heartbeat settings changed. Reopen the editor to review them.")
            # An old host ID must never fall back to an alias, including on bulk updates.
            placeholders = ",".join("?" for _ in host_ids)
            count = connection.execute(f"SELECT count(*) FROM servers WHERE id IN ({placeholders})", host_ids).fetchone()[0]
            if count != len(host_ids):
                raise NotFoundError("A selected host no longer exists. Refresh the inventory and select again.")
            heartbeat_policies.update(connection, host_ids, changes, heartbeat_alerts.defaults(connection), utc_now())
            result = {"policies": heartbeat_policies.all_overrides(connection),
                      "policy_cursor": heartbeat_policies.revision(connection), "alerts": heartbeat_alerts.feed(connection)}
        audit.record("heartbeat_host_settings", actor=actor, count=len(host_ids), fields=sorted(changes))
        return result

    def host_policies(self, identifiers: list[str], changes: dict[str, Any]) -> list[dict[str, Any]]:
        if not 1 <= len(identifiers) <= 64:
            raise ValidationError("Select 1–64 hosts.")
        hosts = [self.database.get_server(item) for item in identifiers]
        if changes:
            result = self.configure_hosts([host["id"] for host in hosts], changes)
            defaults = result["alerts"]["settings"]
            policies = result["policies"]
        else:
            with closing(self.database.connect()) as connection:
                connection.execute("BEGIN")
                defaults = heartbeat_alerts.defaults(connection)
                policies = {host["id"]: heartbeat_policies.get(connection, host["id"]) for host in hosts}
        defaults = {**defaults, "interval": self.status().get("interval")}
        rows = []
        for host in hosts:
            policy = policies.get(host["id"], {})
            rows.append({"id": host["id"], "alias": host["alias"], "overrides": policy,
                         "effective": heartbeat_policies.effective(defaults, policy)})
        return rows

    def settings(self, *, identifiers: list[str] | None, interval: int, timeout: int,
                 concurrency: int, ids_only: bool = False) -> dict[str, Any]:
        check_schedule(interval, timeout, concurrency)
        if identifiers == []:
            raise ValidationError("Select at least one host or omit the selection to monitor all hosts.")
        selected = None
        if identifiers is not None:
            if ids_only:
                # A deleted row's ID must never be reinterpreted as another host's alias.
                selected = list(dict.fromkeys(identifiers))
                if not set(selected).issubset(host["id"] for host in self.database.list_servers()):
                    raise NotFoundError("A selected heartbeat host no longer exists. Refresh the inventory.")
            else:
                selected = list(dict.fromkeys(self.database.get_server(item)["id"] for item in identifiers))
        return dict(interval=interval, timeout=timeout, concurrency=concurrency, host_ids=selected)

    def start(self, *, identifiers: list[str] | None = None, interval: int = 30, timeout: int = 5,
              concurrency: int = 4, actor: str = "cli") -> dict[str, Any]:
        options = self.settings(identifiers=identifiers, interval=interval, timeout=timeout, concurrency=concurrency)
        if self._state():
            raise ConflictError("Heartbeat service is already running. Stop it before changing settings.")
        run_id = uuid.uuid4().hex
        options.update(run_id=run_id, actor=actor)
        # Keep launch material, UI sessions and any inherited AskPass context
        # out of the daemon. SSHRunner creates fresh descriptors per profile.
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("SSM_", "HOPLOOM_", "SSH_ASKPASS", "DSH_"))}
        env.update(SSM_DATA_DIR=str(self.database.path.resolve().parent), SSM_RUNTIME_DIR=str(runtime_dir()),
                   SSM_ORIGINAL_SSH_CONFIG=str(original_ssh_config_path()))
        if "HOPLOOM_EXECUTOR" in os.environ:
            env["HOPLOOM_EXECUTOR"] = os.environ["HOPLOOM_EXECUTOR"]
        try:
            ensure_private_dir(self.directory)
            process = subprocess.Popen(
                [sys.executable, "-m", "ssh_server_manager.heartbeat"],
                cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name != "nt",
                creationflags=(subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                               if os.name == "nt" else 0),
            )
            # Use a pipe so the selection is independent of argv length and
            # no host identifiers appear in the process table.
            assert process.stdin is not None
            with process.stdin:
                process.stdin.write(json.dumps([str(self.database.path.resolve()), options]).encode())
        except (OSError, RuntimeError) as exc:
            raise ValidationError("Could not launch the local heartbeat service.") from exc
        threading.Thread(target=process.wait, daemon=True).start()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            state = self._state()
            if state and state["run_id"] == run_id:
                state.pop("run_id")
                return state
            if process.returncode == 3:
                raise ConflictError("Another heartbeat service is already running.")
            if process.returncode is not None:
                raise ValidationError("Heartbeat service exited during startup. Run 'hoploom doctor'.")
            time.sleep(0.05)
        self._stop_path(run_id).touch(mode=0o600)
        raise ValidationError("Heartbeat startup timed out. Check 'hoploom heartbeat status'.")

    def stop(self, *, started_at: str | None = None, actor: str = "cli") -> dict[str, Any]:
        state = self._state()
        if not state:
            return {"running": False}
        if started_at is not None and state["started_at"] != started_at:
            raise ConflictError("The heartbeat service changed. Refresh its status before stopping it.")
        marker = self._stop_path(state["run_id"])
        marker.touch(mode=0o600)
        audit.record("heartbeat_stop", actor=actor)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            current = self._state()
            if not current or current["run_id"] != state["run_id"]:
                marker.unlink(missing_ok=True)
                return self.status()
            time.sleep(0.05)
        raise ValidationError("Heartbeat shutdown is still pending. Check 'hoploom heartbeat status'.")

    def serve(self, *, run_id: str, interval: int, timeout: int, concurrency: int,
              host_ids: list[str] | None, actor: str) -> int:
        if not self.lock.acquire():
            return 3
        marker = self._stop_path(run_id)
        cancel = CancellationToken()
        runner = SSHRunner(self.database)
        state = dict(running=True, pid=os.getpid(), run_id=run_id, started_at=utc_now(),
                     interval=interval, timeout=timeout, concurrency=concurrency, host_ids=host_ids,
                     last_completed_at=None, checked=0, failed=0, paused_ids=[], error_code=None)

        interrupted = False

        def request_stop(*_args: Any) -> None:
            # Never acquire the event's lock from a Python signal handler.
            nonlocal interrupted
            interrupted = True

        def watch_stop() -> None:
            while not cancel.wait(0.2):
                if interrupted or marker.exists() or not self.database.path.exists():
                    cancel.set()
                    return

        try:
            signal.signal(signal.SIGTERM, request_stop)
            signal.signal(signal.SIGINT, request_stop)
            # A new run never sends desktop messages from a previous session.
            with self.database.transaction() as connection:
                connection.execute("UPDATE heartbeat_events SET desktop_pending = 0 WHERE desktop_pending = 1")
            threading.Thread(target=watch_stop, daemon=True).start()
            threading.Thread(target=watch_notifications, args=(self.database, cancel), daemon=True).start()
            self._publish(state)
            audit.record("heartbeat_start", actor=actor, interval=interval, timeout=timeout,
                         concurrency=concurrency, scope="all" if host_ids is None else "selected",
                         count=len(host_ids) if host_ids is not None else None)
            schedule = HeartbeatSchedule(interval, host_ids)
            with (ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="heartbeat") as pool,
                  closing(self.database.connect()) as reader):
                while not cancel.is_set() and not marker.exists():
                    start = time.monotonic()
                    try:
                        with reader:
                            reader.execute("BEGIN")
                            due = schedule.due(reader, start)
                        if due is None:
                            cancel.wait(min(1.0, max(0.05, schedule.next_at - start)))
                            continue
                        report = self.sweep(runner, pool, cancel, host_ids=host_ids, timeout=timeout, due=due)
                        state.update(report, last_completed_at=utc_now())
                    except _LOCAL_ERRORS:
                        state.update(error_code="heartbeat-unavailable")
                    if cancel.is_set() or marker.exists():
                        break
                    self._publish(state)
                    cancel.wait(min(1.0, max(0.5, schedule.next_at - time.monotonic())))
        finally:
            cancel.set()
            try:
                runner.close()
                with self._status_access():
                    _retry_windows_sharing(lambda: self.state_path.unlink(missing_ok=True))
                marker.unlink(missing_ok=True)
            finally:
                self.lock.release()
        return 0

    def sweep(self, runner: SSHRunner, pool: ThreadPoolExecutor, cancel: CancellationToken, *,
              host_ids: list[str] | None, timeout: int, due: dict[str, int] | None = None) -> dict[str, Any]:
        """Publish each result as it arrives. Never overlap rounds or retry failed logins."""
        inventory = self.database.list_servers()
        selected = set(host_ids) if host_ids is not None else None
        # Order the full graph, including slower or unselected intermediate
        # jumps. Only scheduled hosts actually sign in. This also propagates a
        # newly paused jump before probing a due descendant in the same batch.
        waiting = {host["alias"].casefold(): host for host in inventory}
        scheduled = {host["id"] for host in inventory if (selected is None or host["id"] in selected)
                     and (due is None or host["id"] in due)}
        paused = {host["alias"].casefold() for host in inventory if host["last_test_error_code"] in _PAUSE}
        report = {"checked": 0, "failed": 0, "paused_ids": [], "error_code": None}
        if not scheduled:
            return report
        with tempfile.TemporaryDirectory(prefix="heartbeat-", dir=runtime_dir()) as directory:
            # One immutable, private config per round. Do not rewrite the
            # interactive client's managed config or borrow any of its masters.
            config = render_config(self.database, destination=Path(directory) / "ssh.conf",
                                   ssh_binary=runner.ssh_binary)
            config.write_bytes(_POLICY + config.read_bytes())

            def probe(host: dict[str, Any]) -> str | None:
                if cancel.is_set():
                    return "skipped"
                try:
                    current = self.database.get_server(host["id"])
                    if any(current[key] != host[key] for key in ("id", "updated_at", "last_test_at")) or cancel.is_set():
                        return "skipped"
                    start = time.monotonic()
                    deadline = min(timeout, due[host["id"]]) if due is not None else timeout
                    code = runner.heartbeat(host, config, timeout=deadline, cancel=cancel)
                    elapsed = round((time.monotonic() - start) * 1000)
                    if cancel.is_set() or not self.database.record_heartbeat(host, latency_ms=elapsed, error_code=code):
                        return "skipped"
                    return code
                except (OperationCancelled, NotFoundError):
                    return "skipped"
                except _LOCAL_ERRORS:
                    return "local-error"

            while waiting and not cancel.is_set():
                # Check selected jump hosts first. A rejected jump must not be
                # retried on behalf of every target behind it.
                ready = [alias for alias, host in waiting.items()
                         if not any(hop.casefold() in waiting for hop in host["proxy_jumps"])]
                if not ready:
                    report["error_code"] = "invalid-route"
                    break
                batch = []
                for alias in ready:
                    host = waiting.pop(alias)
                    if any(hop.casefold() in paused for hop in host["proxy_jumps"]):
                        paused.add(alias)
                    if host["id"] in scheduled and alias not in paused:
                        batch.append(host)
                for host, code in zip(batch, pool.map(probe, batch)):
                    if code == "skipped":
                        continue
                    if code == "local-error":
                        report["error_code"] = "heartbeat-unavailable"
                        continue
                    report["checked"] += 1
                    if code:
                        report["failed"] += 1
                    if code in _PAUSE:
                        paused.add(host["alias"].casefold())
        report["paused_ids"] = [host["id"] for host in inventory if host["alias"].casefold() in paused
                                and (selected is None or host["id"] in selected)]
        return report


if __name__ == "__main__":
    database_path, settings = json.load(sys.stdin)
    raise SystemExit(HeartbeatService(Database(database_path)).serve(**settings))
