"""Per-inventory alert policy and transitions, in the observation's SQLite transaction."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import heartbeat_policies as policies
from .host_metadata import SLURM_JOB_REQUIRED, UNREACHABLE_ERRORS
from .validation import ValidationError


_KEY = "heartbeat.alerts"
_DEFAULT = {"enabled": False, "failure_threshold": 3, "desktop_enabled": False}
HISTORY_LIMIT = 50


def _valid(options: dict[str, Any]) -> bool:
    return (isinstance(options, dict) and options.keys() == _DEFAULT.keys()
            and type(options["enabled"]) is bool and type(options["desktop_enabled"]) is bool
            and (options["enabled"] or not options["desktop_enabled"])
            and type(options["failure_threshold"]) is int and 1 <= options["failure_threshold"] <= 30)


def defaults(connection: sqlite3.Connection) -> dict[str, Any]:
    row = connection.execute("SELECT value FROM settings WHERE key = ?", (_KEY,)).fetchone()
    if row:
        try:
            options = json.loads(row[0])
            if _valid(options):
                return options
        except ValueError:
            pass
    return _DEFAULT.copy()


def configure(connection: sqlite3.Connection, now: str, *, enabled: bool, failure_threshold: int | None,
              desktop_enabled: bool = False) -> dict[str, Any]:
    if failure_threshold is None:
        failure_threshold = defaults(connection)["failure_threshold"]
    options = dict(enabled=enabled, failure_threshold=failure_threshold, desktop_enabled=desktop_enabled)
    if not _valid(options):
        raise ValidationError("Use 1–30 consecutive failures. Desktop notifications require alerts to be enabled.")
    connection.execute(
        """INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at""",
        (_KEY, json.dumps(options), now),
    )
    if not desktop_enabled:
        # Explicit per-host opt-ins still apply when the inventory default is off.
        affected = connection.execute(
            """SELECT server_id FROM heartbeat_streaks UNION
               SELECT server_id FROM heartbeat_events WHERE desktop_pending = 1"""
        ).fetchall()
        for (host_id,) in affected:
            policies.clear_muted(connection, host_id, policies.effective(options, policies.get(connection, host_id)))
    return feed(connection)


def forget(connection: sqlite3.Connection, host_id: str) -> None:
    """A replacement endpoint must not inherit an incident from its predecessor."""
    connection.execute("DELETE FROM heartbeat_streaks WHERE server_id = ?", (host_id,))
    connection.execute("DELETE FROM heartbeat_events WHERE server_id = ?", (host_id,))


def observe(connection: sqlite3.Connection, host_id: str, now: str, error: str | None) -> None:
    options = policies.effective(defaults(connection), policies.get(connection, host_id))
    if not options["enabled"]:
        return
    row = connection.execute(
        "SELECT failures, offline FROM heartbeat_streaks WHERE server_id = ?", (host_id,),
    ).fetchone()
    failures, offline = row or (0, False)
    if error == SLURM_JOB_REQUIRED:
        # The node answered with an allocation policy, not a successful login.
        # Retire stale network alarms without announcing a recovery.
        if row:
            connection.execute("DELETE FROM heartbeat_streaks WHERE server_id = ?", (host_id,))
        if offline:
            connection.execute(
                "UPDATE heartbeat_events SET desktop_pending = 0 WHERE server_id = ? AND kind = 'offline' AND desktop_pending = 1",
                (host_id,),
            )
        return
    if error is None:
        if not row:
            return
        connection.execute("DELETE FROM heartbeat_streaks WHERE server_id = ?", (host_id,))
        if not offline:
            return
        kind = "recovered"
    elif error in UNREACHABLE_ERRORS:
        failures += 1
        crossed = failures >= options["failure_threshold"]
        connection.execute(
            """INSERT INTO heartbeat_streaks(server_id, failures, offline) VALUES (?, ?, ?)
               ON CONFLICT(server_id) DO UPDATE SET failures = excluded.failures, offline = excluded.offline""",
            (host_id, failures, offline or crossed),
        )
        if offline or not crossed:
            return
        kind = "offline"
    else:
        # An authentication, host key or local failure breaks a pending streak.
        # It cannot establish that a previously unreachable endpoint answered.
        if row and not offline:
            connection.execute("DELETE FROM heartbeat_streaks WHERE server_id = ?", (host_id,))
        return
    connection.execute(
        """INSERT INTO heartbeat_events(server_id, kind, occurred_at, failures, desktop_pending)
           VALUES (?, ?, ?, ?, ?)""", (host_id, kind, now, failures, options["desktop_enabled"]),
    )
    connection.execute(
        """DELETE FROM heartbeat_events WHERE id <= (
               SELECT id FROM heartbeat_events ORDER BY id DESC LIMIT 1 OFFSET ?
           )""", (HISTORY_LIMIT,),
    )


def feed(connection: sqlite3.Connection) -> dict[str, Any]:
    offline = connection.execute("SELECT server_id FROM heartbeat_streaks WHERE offline = 1 ORDER BY server_id")
    recent = connection.execute(
        """SELECT id, server_id AS host_id, kind, occurred_at, failures, desktop_failed
           FROM heartbeat_events ORDER BY id DESC"""
    )
    return {"settings": defaults(connection), "offline_ids": [row[0] for row in offline],
            "recent": [{**dict(row), "desktop_failed": bool(row["desktop_failed"])} for row in recent]}
