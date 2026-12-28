"""Sparse host overrides stored alongside the other local inventory settings."""
from __future__ import annotations

import json
import sqlite3
from typing import Any
import uuid

from .validation import ValidationError


_PREFIX = "heartbeat.host."
_REVISION = "heartbeat.policy_revision"
FIELDS = ("interval", "failure_threshold", "enabled", "desktop_enabled")
_UPSERT = """INSERT INTO settings(key, value, updated_at) VALUES (?, ?, ?)
             ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"""


def validate(changes: dict[str, Any]) -> None:
    if not changes or changes.keys() - set(FIELDS):
        raise ValidationError("Choose at least one heartbeat setting to change.")
    for field, low, high in (("interval", 5, 240), ("failure_threshold", 1, 30)):
        value = changes.get(field)
        if value is not None and (type(value) is not int or not low <= value <= high):
            raise ValidationError(f"Use a whole number from {low} to {high} for {field}.")
    for field in ("enabled", "desktop_enabled"):
        if changes.get(field) is not None and type(changes[field]) is not bool:
            raise ValidationError("Notification switches must be on, off or inherited.")


def _decode(raw: str) -> dict[str, Any]:
    try:
        values = json.loads(raw)
        if isinstance(values, dict):
            validate(values)
            return {key: value for key, value in values.items() if value is not None}
    except ValueError:
        pass
    # Damaged local data must never grant notification permission.
    return {"enabled": False, "desktop_enabled": False}


def get(connection: sqlite3.Connection, host_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT value FROM settings WHERE key = ?", (_PREFIX + host_id,)).fetchone()
    return _decode(row[0]) if row else {}


def all_overrides(connection: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = connection.execute("SELECT key, value FROM settings WHERE key GLOB ?", (_PREFIX + "*",))
    return {key[len(_PREFIX):]: _decode(raw) for key, raw in rows}


def revision(connection: sqlite3.Connection) -> str:
    row = connection.execute("SELECT value FROM settings WHERE key = ?", (_REVISION,)).fetchone()
    return row[0] if row else "0"


def _changed(connection: sqlite3.Connection, now: str) -> None:
    connection.execute(_UPSERT, (_REVISION, uuid.uuid4().hex, now))


def forget(connection: sqlite3.Connection, host_id: str, now: str) -> None:
    if connection.execute("DELETE FROM settings WHERE key = ?", (_PREFIX + host_id,)).rowcount:
        _changed(connection, now)


def effective(defaults: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    settings = {**defaults, **overrides}
    if not settings["enabled"]:
        settings["desktop_enabled"] = False
    return settings


def clear_muted(connection: sqlite3.Connection, host_id: str, settings: dict[str, Any]) -> None:
    if not settings["enabled"]:
        connection.execute("DELETE FROM heartbeat_streaks WHERE server_id = ?", (host_id,))
    if not settings["desktop_enabled"]:
        connection.execute("UPDATE heartbeat_events SET desktop_pending = 0 WHERE server_id = ? AND desktop_pending = 1",
                           (host_id,))


def update(connection: sqlite3.Connection, host_ids: list[str], changes: dict[str, Any],
           defaults: dict[str, Any], now: str) -> None:
    """Omission preserves a field. Explicit null restores inheritance."""
    validate(changes)
    changed = False
    for host_id in host_ids:
        previous = get(connection, host_id)
        merged = {key: value for key, value in {**previous, **changes}.items() if value is not None}
        if merged == previous:
            continue
        if merged:
            connection.execute(_UPSERT, (_PREFIX + host_id, json.dumps(merged), now))
        else:
            connection.execute("DELETE FROM settings WHERE key = ?", (_PREFIX + host_id,))
        clear_muted(connection, host_id, effective(defaults, merged))
        changed = True
    if changed:
        _changed(connection, now)
