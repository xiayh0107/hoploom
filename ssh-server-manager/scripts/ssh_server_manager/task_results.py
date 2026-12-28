"""Stable task metadata shared by the local CLI, HTTP checks and MCP.

Build it from typed outcomes, never from free text or command arguments.
"""
from __future__ import annotations

from typing import Any

from .db import ConflictError, NotFoundError
from .host_metadata import SLURM_JOB_REQUIRED
from .operations import OperationError
from .validation import ALIAS_RE, ValidationError
from .vault import VaultError


MCP_ACTIONS = {
    "list_hosts": "server.list", "test_host": "server.test",
    "run_command": "exec", "list_tunnels": "tunnel.status", "host_skills": "skill.resolve",
}
# File operations in the CLI include downloads, uploads and recursive copies.
# A lost connection can leave a partial effect on either side.
EFFECTS = {"exec", "file.transfer"}
_ALIASES = {
    "auth_failed": "authentication-failed", "permission_denied": "permission-denied",
    "not_found": "not-found", "not_a_directory": "not-a-directory", "too_large": "too-large",
    "executor_unavailable": "executor-unavailable", "cancelled": "canceled",
}
_STEPS = {
    SLURM_JOB_REQUIRED: "check-slurm-allocation",
    "authentication-failed": "review-credential", "dns-failed": "check-dns",
    "timeout": "check-route", "connection-refused": "check-route",
    "network-unreachable": "check-route", "unreachable": "check-route",
    "host-key-untrusted": "verify-fingerprint", "permission-denied": "check-permissions",
    "ssh-not-found": "run-doctor", "executor-unavailable": "run-doctor",
    "environment-not-selected": "select-host", "host-not-found": "select-host",
    "skill-unavailable": "review-skill", "vault-unavailable": "unlock-vault",
    "invalid-input": "review-input", "not-found": "check-path", "not-a-directory": "check-path",
    "exists": "review-destination", "too-large": "check-limits", "unsupported": "check-capability",
    "busy": "wait-for-capacity", "conflict": "refresh", "canceled": "stop",
    "permission-required": "request-authorization", "ssh-failed": "review-connection",
    "command-failed": "verify-outcome", "operation-failed": "review-failure",
    "result-too-large": "narrow-selection",
}
_TRANSIENT = {"busy", "timeout", "dns-failed", "connection-refused", "network-unreachable", "unreachable"}


def exception_code(exc: Exception) -> str:
    if isinstance(exc, OperationError):
        return exc.code
    if getattr(exc, "error_code", None):
        return exc.error_code
    if isinstance(exc, NotFoundError):
        return "host-not-found"
    if isinstance(exc, VaultError):
        return "vault-unavailable"
    if isinstance(exc, PermissionError):
        return "permission-denied"
    if isinstance(exc, ConflictError):
        return "conflict"
    if isinstance(exc, ValidationError):
        return "invalid-input"
    return "operation-failed"


def task(action: str, targets: list[str], *, code: str | None = None) -> dict[str, Any]:
    """Retryable is conditional on remediation and authorization, never permission to replay."""
    code = _ALIASES.get(code, code)
    if code is not None and code not in _STEPS:
        code = "operation-failed"
    step = _STEPS.get(code, "none")
    if action in EFFECTS and code in (_TRANSIENT | {"ssh-failed", "operation-failed", "canceled"}) - {"busy"}:
        step = "verify-outcome"
    return {
        "action": action,
        "target": [item for item in targets if isinstance(item, str) and ALIAS_RE.fullmatch(item)],
        "status": "canceled" if code == "canceled" else "failed" if code else "succeeded",
        "error_code": code, "retryable": code in _TRANSIENT and action not in EFFECTS,
        "next_step": step,
    }


def from_result(action: str, result: dict[str, Any], targets: list[str]) -> dict[str, Any]:
    if result.get("alias"):
        targets = [result["alias"]]
    elif action == "skill.resolve" and result.get("hosts"):
        targets = [host["alias"] for host in result["hosts"]]
    code = result.get("error_code")
    if not result.get("ok", True) or result.get("returncode", 0):
        if action == "skill.resolve":
            code = "skill-unavailable"
        elif action == "exec" and result.get("returncode") not in (None, 0, 124, 127, 255):
            code = "permission-denied" if code in {"authentication-failed", "permission_denied"} else "command-failed"
        code = code or "operation-failed"
    return task(action, targets, code=code)


def summary(action: str, result: Any, targets: list[str]) -> dict[str, Any]:
    """Minimize CLI task responses. Legacy --json remains available for full authorized results."""
    record = result if isinstance(result, dict) else {}
    metadata = from_result(action, record, targets)
    output = {"ok": metadata["status"] == "succeeded", "task": metadata}
    if action in {"server.list", "tunnel.status", "skill.resolve"}:
        fields = {
            "server.list": ("id", "alias", "availability", "is_default", "last_heartbeat_at"),
            "tunnel.status": ("id", "name", "server", "running"),
            "skill.resolve": ("id", "name", "status", "applies_to"),
        }[action]
        key = {"server.list": "hosts", "tunnel.status": "tunnels", "skill.resolve": "skills"}[action]
        rows = record.get(key, []) if isinstance(result, dict) else result
        output[key] = [{k: row[k] for k in fields if k in row} for row in rows]
    else:
        output.update({key: record[key] for key in ("latency_ms", "returncode", "direction", "bytes")
                       if key in record})
    return output
