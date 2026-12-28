"""Optional, local desktop delivery. Only the worker holding the inventory lock dispatches."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading

from .db import Database, DatabaseError


_MAC = """on run argv
    display notification (item 2 of argv) with title (item 1 of argv)
end run"""

# Keep the tray icon alive long enough to display the balloon. No notification
# content is ever interpolated into either script.
_WINDOWS = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$icon = New-Object System.Windows.Forms.NotifyIcon
try {
    $icon.Icon = [System.Drawing.SystemIcons]::Information
    $icon.Visible = $true
    $icon.ShowBalloonTip(5000, $env:HOPLOOM_TITLE, $env:HOPLOOM_BODY, [System.Windows.Forms.ToolTipIcon]::Info)
    Start-Sleep -Seconds 5
} finally {
    $icon.Dispose()
}
"""


def notify(title: str, body: str) -> bool:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("SSM_", "HOPLOOM_", "SSH_", "DSH_"))}
    if sys.platform == "darwin":
        command = ["/usr/bin/osascript", "-e", _MAC, title, body]
    elif sys.platform.startswith("linux"):
        binary = shutil.which("notify-send")
        if not binary:
            return False
        command = [binary, "-a", "Hoploom", "--", title, body]
    elif sys.platform == "win32" and os.environ.get("SystemRoot"):
        binary = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = [str(binary), "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-Command", _WINDOWS]
        env.update(HOPLOOM_TITLE=title, HOPLOOM_BODY=body)
    else:
        return False
    try:
        result = subprocess.run(command, env=env, timeout=10, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def deliver_pending(database: Database) -> None:
    # Claim the batch before touching the desktop. Even a crashed helper
    # cannot replay a notification or hold up an SSH result's transaction.
    with database.transaction() as connection:
        rows = connection.execute(
            """SELECT e.id, e.kind, e.failures, s.alias FROM heartbeat_events e
               JOIN servers s ON s.id = e.server_id WHERE e.desktop_pending = 1 ORDER BY e.id"""
        ).fetchall()
        connection.execute("UPDATE heartbeat_events SET desktop_pending = 0 WHERE desktop_pending = 1")
    if not rows:
        return
    if len(rows) == 1:
        row = rows[0]
        offline = row["kind"] == "offline"
        title = "Hoploom · Host offline" if offline else "Hoploom · Back online"
        checks = "check" if row["failures"] == 1 else "checks"
        body = (f"{row['alias']} · {row['failures']} failed {checks}" if offline
                else f"{row['alias']} · SSH check succeeded")
    else:
        offline_count = sum(row["kind"] == "offline" for row in rows)
        title = f"Hoploom · {offline_count} offline · {len(rows) - offline_count} recovered"
        body = ", ".join(row["alias"] for row in rows[:3]) + (" …" if len(rows) > 3 else "")
    if not notify(title, body):
        with database.transaction() as connection:
            connection.executemany("UPDATE heartbeat_events SET desktop_failed = 1 WHERE id = ?",
                                   [(row["id"],) for row in rows])


def watch_notifications(database: Database, cancel: threading.Event) -> None:
    while not cancel.is_set() and database.path.is_file():
        try:
            # Keep an idle reader without a transaction. Only inspect the
            # bounded queue when another connection has actually committed.
            with closing(database.connect()) as connection:
                previous = None
                while not cancel.wait(1):
                    version = connection.execute("PRAGMA data_version").fetchone()[0]
                    if version == previous:
                        continue
                    previous = version
                    pending = connection.execute(
                        "SELECT 1 FROM heartbeat_events WHERE desktop_pending = 1 LIMIT 1"
                    ).fetchone()
                    if pending and not cancel.is_set() and database.path.is_file():
                        deliver_pending(database)
        except (OSError, sqlite3.Error, DatabaseError):
            # Notification delivery must never mark a host offline or stop monitoring.
            cancel.wait(2)
