"""A thin MCP server for agents that only speak MCP.

The Agent Skill remains the recommended path: it is a document an agent reads, it
costs one tool call, and it can explain *why*. This wrapper exists for clients
that cannot read a Skill, so it is deliberately the smallest surface that is
still useful, and it is bounded by three rules:

* **Read-only by default.** Listing hosts, routes, saved directories and tunnel
  profiles never connects to anything. Reaching a host (`test_host`) needs
  `--allow-remote`; running a command needs `--allow-exec` *and* a matching
  `--allow-command` pattern.
* **No secret-bearing results.** There is no reveal tool, and every result is
  built from local metadata, so a tool call cannot hand a vault value to a model.
* **Every acting call is audited** under actor `mcp`, so a human can see what an
  agent did through this interface exactly as they can for the CLI.

Two transports share that policy and the same message handler. The stdio binding
is the default: one JSON-RPC 2.0 message per line on stdin, one per line on
stdout, logs on stderr only. `serve_http` exists for clients that cannot spawn a
process, and it is deliberately narrow: a loopback-only listener, a bearer token
required on every request, and any request carrying an `Origin` header refused —
a browser page therefore cannot drive it even if it learns the token, because
nothing about this server should be reachable from a web origin.
"""

from __future__ import annotations

import fnmatch
import json
import sys
from typing import Any, Callable, Iterable, TextIO

from . import __version__, audit, task_results
from .operations import OperationError
from .ssh_runner import SSHError
from .vault import VaultError
from .application import ApplicationServices
from .db import Database, DatabaseError
from .host_metadata import SLURM_GUIDANCE, SLURM_JOB_REQUIRED
from .paths import managed_ssh_config_path
from .plugin_manifest import PluginError, find_operation
from .plugin_runtime import render_argv, validate_operation_params
from .validation import ValidationError

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "hoploom"

MAX_TEXT_RESULT_BYTES = 256 * 1024


class ToolError(Exception):
    """A tool call failed; reported to the model, not to stderr."""


class ToolDenied(ToolError):
    """The tool or command has not been authorized."""


def _task_context(params: Any) -> tuple[str | None, list[str]]:
    if not isinstance(params, dict):
        return None, []
    name, arguments = str(params.get("name")), params.get("arguments")
    action = task_results.MCP_ACTIONS.get(name)
    if not isinstance(arguments, dict) or name == "list_hosts":
        return action, []
    hosts = arguments.get("hosts") if name == "host_skills" else [arguments.get("host")]
    return action, hosts if isinstance(hosts, list) else []


# --- tool definitions -------------------------------------------------------------


READ_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_hosts",
        "description": (
            "List managed SSH hosts from local metadata: alias, hostname, port, "
            "username, tags, notes, ProxyJump, default, cached availability and last successful "
            "heartbeat. Pass selected_id from this chat to switch or confirm its target, "
            "then use the ID explicitly and resolve host_skills again. Follow next_offset "
            "for more hosts. Contacts no host and changes no saved preference."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "case-insensitive filter"},
                "tag": {"type": "string", "description": "only hosts with this tag"},
                "selected_id": {"type": "string", "minLength": 1, "description": "Host ID for this conversation only"},
                "offset": {"type": "integer", "minimum": 0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "host_route",
        "description": (
            "Resolve the ProxyJump hops a connection to one host would use, from "
            "saved metadata only."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"host": {"type": "string", "description": "alias or id"}},
            "required": ["host"],
            "additionalProperties": False,
        },
    },
    {
        "name": "saved_paths",
        "description": (
            "Resolve the working directories the user saved for one or more hosts. "
            "These are metadata the user wrote, not proof a path exists."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hosts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "aliases or ids",
                }
            },
            "required": ["hosts"],
            "additionalProperties": False,
        },
    },
    {
        "name": "host_skills",
        "description": (
            "Resolve which local Agent Skills are bound to one or more hosts. "
            "Returns registry metadata and never a skill body."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hosts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "aliases or ids",
                }
            },
            "required": ["hosts"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_tunnels",
        "description": (
            "List saved port-forwarding profiles and whether this machine is "
            "currently running each one. Contacts no host."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "only profiles for this host"}
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "runtime_capabilities",
        "description": (
            "Report which tools and capabilities this machine offers (mount, mosh, "
            "session logging, plugins) and whether remote and exec tools are enabled."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "resolve_plugins",
        "description": (
            "Resolve local file-preview and host-service plugins matching target hosts "
            "and/or a remote filename, including operation schemas and approval status. "
            "Contacts no host and reads no secret."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hosts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "optional server aliases or ids",
                },
                "filename": {"type": "string", "description": "optional remote filename or path"},
                "size_bytes": {"type": "integer", "minimum": 0},
                "mime_type": {"type": "string"},
                "capability": {
                    "type": "string",
                    "enum": ["file.previewer", "host.service", "host.probe", "workflow.action"],
                },
            },
            "additionalProperties": False,
        },
    },
]

REMOTE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "test_host",
        "description": (
            "Check SSH for one confirmed, authorized target. This signs in remotely. "
            "Read task.next_step on failure and verify trust before another attempt."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "alias or id"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 60},
            },
            "required": ["host"],
            "additionalProperties": False,
        },
    },
    {
        "name": "preview_file",
        "description": (
            "Preview a remote regular file using a matched or explicit file.previewer "
            "plugin, returning bounded Tier 1 ViewBlocks. Requires --allow-remote."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "alias or id"},
                "path": {"type": "string", "description": "remote file path"},
                "plugin": {"type": "string", "description": "optional plugin key or id"},
                "operation": {"type": "string", "description": "optional operation id"},
                "max_bytes": {"type": "integer", "minimum": 1, "maximum": 10485760},
            },
            "required": ["host", "path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "invoke_plugin",
        "description": (
            "Run a read-only host plugin operation (local_metadata plugins require "
            "--allow-remote; ssh_exec plugins additionally require --allow-exec and "
            "a matching --allow-command pattern). Mutating operations are disabled via MCP."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "host": {"type": "string", "description": "alias or id"},
                "plugin": {"type": "string", "description": "plugin key or id"},
                "operation": {"type": "string", "description": "optional operation id"},
                "params": {"type": "object", "description": "optional validated operation parameters"},
            },
            "required": ["host", "plugin"],
            "additionalProperties": False,
        },
    },
]

EXEC_TOOL: dict[str, Any] = {
    "name": "run_command",
    "description": (
        "Run one command on a host with argument-per-item quoting (no local "
        "shell). Disabled unless the server was started with --allow-exec and the "
        "command matches an allowed pattern. Confirm target and authorization first. "
        "Verify the remote outcome after interruption before considering another run."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "host": {"type": "string", "description": "alias or id"},
            "command": {
                "type": "array",
                "items": {"type": "string"},
                "minItems": 1,
                "description": "executable and arguments, not a shell string",
            },
            "timeout": {"type": "integer", "minimum": 1, "maximum": 600},
        },
        "required": ["host", "command"],
        "additionalProperties": False,
    },
}


class Policy:
    """What this server instance is allowed to do."""

    def __init__(
        self,
        *,
        allow_remote: bool = False,
        allow_exec: bool = False,
        allow_commands: Iterable[str] = (),
    ) -> None:
        self.allow_remote = allow_remote
        self.allow_exec = allow_exec
        self.allow_commands = tuple(pattern for pattern in allow_commands if pattern)

    def command_allowed(self, command: list[str]) -> bool:
        if not self.allow_exec or not self.allow_commands or not command:
            return False
        text = " ".join(command)
        return any(
            fnmatch.fnmatchcase(text, pattern) or fnmatch.fnmatchcase(command[0], pattern)
            for pattern in self.allow_commands
        )


class McpServer:
    def __init__(
        self,
        database: Database,
        *,
        policy: Policy | None = None,
        services: ApplicationServices | None = None,
    ) -> None:
        self.database = database
        self.policy = policy or Policy()
        self.services = services or ApplicationServices(database)
        self.initialized = False

    # --- protocol ------------------------------------------------------------------

    def tools(self) -> list[dict[str, Any]]:
        available = list(READ_TOOLS)
        if self.policy.allow_remote:
            available.extend(REMOTE_TOOLS)
        if self.policy.allow_exec:
            available.append(EXEC_TOOL)
        return available

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Dispatch one JSON-RPC message; returns a response or None."""
        method = message.get("method")
        request_id = message.get("id")
        is_notification = "id" not in message
        if not isinstance(method, str):
            if is_notification:
                return None
            return _error(request_id, -32600, "invalid request: method must be a string")
        try:
            if method == "initialize":
                params = message.get("params")
                result = self._initialize(params if isinstance(params, dict) else {})
            elif method == "notifications/initialized":
                self.initialized = True
                return None
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tools()}
            elif method == "tools/call":
                result = self._call_tool(message.get("params"))
            else:
                if is_notification:
                    return None
                return _error(request_id, -32601, f"method not found: {method}")
        except (ToolError, ValidationError, DatabaseError, PluginError, OperationError, SSHError, VaultError) as exc:
            if is_notification:
                return None
            local = isinstance(exc, (OperationError, SSHError, VaultError))
            action, targets = _task_context(message.get("params")) if method == "tools/call" else (None, [])
            # Database and validation exceptions can contain client-supplied
            # identifiers or local paths. Task clients have typed recovery.
            safe = isinstance(exc, ToolError) or (not action and not local)
            response = _error(request_id, -32603 if local else -32602,
                              str(exc) if safe else "Task could not finish")
            if action:
                code = "permission-required" if isinstance(exc, ToolDenied) else (
                    "invalid-input" if isinstance(exc, ToolError) else task_results.exception_code(exc))
                response["error"]["data"] = {"task": task_results.task(action, targets, code=code)}
            return response
        except Exception as exc:  # noqa: BLE001 - a server must not die on one call
            print(f"mcp: internal error ({type(exc).__name__})", file=sys.stderr)
            if is_notification:
                return None
            response = _error(request_id, -32603, "internal error")
            action, targets = _task_context(message.get("params")) if method == "tools/call" else (None, [])
            if action:
                response["error"]["data"] = {"task": task_results.task(action, targets, code="operation-failed")}
            return response
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        version = (
            requested if requested in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION
        )
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {
                "name": SERVER_NAME,
                "version": __version__,
                "title": "Hoploom",
            },
            # Nothing here is a secret; state plainly what the server will not do.
            "instructions": (
                "Local SSH inventory for this machine. Tools are read-only unless the "
                "server was started with --allow-remote or --allow-exec. There is no "
                "way to reveal a stored secret through this server. Keep selected_id in this "
                "conversation only. If the selected hostname, port or username changes, "
                "ask the user to choose again. A default is a suggestion, never authorization. After a "
                "connection failure ask the user to choose a host. Inspect task.status and "
                "task.next_step. Confirm authorization before login. Never replay a command or transfer."
            ),
        }

    def _call_tool(self, params: Any) -> dict[str, Any]:
        if not isinstance(params, dict):
            raise ToolError("tools/call params must be an object")
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        # An empty list is falsy but is not "no arguments"; treating it as such
        # would quietly accept a malformed request.
        if not isinstance(arguments, dict):
            raise ToolError("tool arguments must be an object")
        handler = self._handlers().get(str(name))
        if handler is None:
            raise ToolDenied("unknown or disabled tool")
        payload = handler(arguments)
        action, targets = _task_context(params)
        if action:
            payload = {**payload, "task": task_results.from_result(action, payload, targets)}
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        if len(text.encode("utf-8")) > MAX_TEXT_RESULT_BYTES:
            # Slicing JSON made status and recovery impossible to parse. The call
            # may already have run, so preserve its outcome without replaying it.
            compact = {"ok": bool(payload.get("ok", True)), "truncated": True, "result_error": "result-too-large"}
            if action:
                compact["task"] = payload["task"]
            text = json.dumps(compact)
            if len(text.encode("utf-8")) > MAX_TEXT_RESULT_BYTES:
                compact.pop("task", None)
                text = json.dumps(compact)
        return {"content": [{"type": "text", "text": text}], "isError": False}

    def _handlers(self) -> dict[str, Callable[[dict[str, Any]], Any]]:
        handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "list_hosts": self._list_hosts,
            "host_route": self._host_route,
            "saved_paths": self._saved_paths,
            "host_skills": self._host_skills,
            "list_tunnels": self._list_tunnels,
            "runtime_capabilities": self._runtime_capabilities,
            "resolve_plugins": self._resolve_plugins,
        }
        if self.policy.allow_remote:
            handlers["test_host"] = self._test_host
            handlers["preview_file"] = self._preview_file
            handlers["invoke_plugin"] = self._invoke_plugin
        if self.policy.allow_exec:
            handlers["run_command"] = self._run_command
        return handlers

    # --- read-only tools -----------------------------------------------------------

    @staticmethod
    def _host_summary(host: dict[str, Any]) -> dict[str, Any]:
        """Only what an agent needs to choose a host; never credential material."""
        return {
            "id": host["id"],
            "alias": host["alias"],
            "is_default": host["is_default"],
            "availability": host["availability"],
            "last_heartbeat_at": host["last_heartbeat_at"],
            "status_expires_at": host["status_expires_at"],
            "last_test_error_code": host.get("last_test_error_code"),
            "hostname": host["hostname"],
            "port": host["port"],
            "username": host["username"],
            "tags": host.get("tags", []),
            "notes": host.get("notes", ""),
            "proxy_jumps": host.get("proxy_jumps", []),
            "credential": host.get("credential_label"),
            "last_test_status": host.get("last_test_status"),
            "last_test_at": host.get("last_test_at"),
            "last_success_at": host.get("last_success_at"),
            "facts": host.get("facts"),
            "geo": host.get("geo"),
        }

    def _list_hosts(self, arguments: dict[str, Any]) -> Any:
        offset = arguments.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise ToolError("'offset' must be a nonnegative integer")
        selected = arguments.get("selected_id")
        if "selected_id" in arguments and (not isinstance(selected, str) or not selected.strip()):
            raise ToolError("'selected_id' must be a saved host ID")
        hosts = self.services.hosts.list(
            query=_string_or_none(arguments.get("query")),
            tag=_string_or_none(arguments.get("tag")),
        )
        # A server may serve unrelated conversations. Keep the override entirely
        # in the call, and never fall back when the chosen ID disappeared.
        target = next((h for h in hosts if (h["id"] == selected if selected else h["is_default"])), None)
        if selected and not target:
            raise ToolError("Selected host is missing from this inventory. List hosts and choose again.")
        # Leave space for the envelope and the extra indentation of array items.
        # The generic text truncation would otherwise produce invalid JSON.
        page = []
        remaining = MAX_TEXT_RESULT_BYTES - 1024
        for host in hosts[offset:]:
            summary = self._host_summary(host)
            encoded = json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8")
            remaining -= len(encoded) + 4 * (encoded.count(b"\n") + 1) + 2
            if remaining < 0 and page:
                break
            page.append(summary)
        end = offset + len(page)
        return {"ok": True, "count": len(hosts), "hosts": page,
                "heartbeat_running": self.services.heartbeat.status()["running"],
                "selected_id": target["id"] if target else None,
                "next_offset": end if end < len(hosts) else None}

    def _host_route(self, arguments: dict[str, Any]) -> Any:
        return self.services.hosts.route(_required_host(arguments))

    def _saved_paths(self, arguments: dict[str, Any]) -> Any:
        return self.services.files.resolve_paths(_required_hosts(arguments))

    def _host_skills(self, arguments: dict[str, Any]) -> Any:
        return self.services.skills.resolve(_required_hosts(arguments))

    def _list_tunnels(self, arguments: dict[str, Any]) -> Any:
        from . import tunnels

        rows = tunnels.summarize(
            self.database, server_identifier=_string_or_none(arguments.get("host"))
        )
        return {"ok": True, "count": len(rows), "tunnels": rows}

    def _runtime_capabilities(self, _arguments: dict[str, Any]) -> Any:
        from .mosh import mosh_capability
        from .mounts import mount_capability

        return {
            "ok": True,
            "version": __version__,
            "database": str(self.database.path),
            "managed_config": str(managed_ssh_config_path()),
            "mount": mount_capability(),
            "mosh": mosh_capability(),
            "remote_tools": self.policy.allow_remote,
            "exec_tools": self.policy.allow_exec,
            "allowed_commands": list(self.policy.allow_commands),
            "plugins": True,
            "file_preview": True,
        }

    def _resolve_plugins(self, arguments: dict[str, Any]) -> Any:
        raw_hosts = arguments.get("hosts")
        hosts: list[str] | None = None
        if raw_hosts is not None:
            if not isinstance(raw_hosts, list) or not all(isinstance(item, str) and item.strip() for item in raw_hosts):
                raise ToolError("'hosts' must be an array of non-empty host aliases")
            hosts = [item.strip() for item in raw_hosts]
        size_bytes = arguments.get("size_bytes")
        if size_bytes is not None and (not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes < 0):
            raise ToolError("'size_bytes' must be a nonnegative integer")
        return self.services.plugins.resolve(
            server_identifiers=hosts,
            filename=_string_or_none(arguments.get("filename")),
            size_bytes=size_bytes,
            mime_type=_string_or_none(arguments.get("mime_type")),
            capability=_string_or_none(arguments.get("capability")),
        )

    # --- acting tools ---------------------------------------------------------------

    def _preview_file(self, arguments: dict[str, Any]) -> Any:
        host = _required_host(arguments)
        path = _string_or_none(arguments.get("path"))
        if not path:
            raise ToolError("'path' is required")
        max_bytes = arguments.get("max_bytes")
        if max_bytes is not None:
            max_bytes = _bounded_int(max_bytes, default=262_144, maximum=10 * 1024 * 1024)
        return self.services.plugins.preview_file(
            host,
            path,
            plugin_identifier=_string_or_none(arguments.get("plugin")),
            operation_id=_string_or_none(arguments.get("operation")),
            max_bytes=max_bytes,
            actor="mcp",
        )

    def _invoke_plugin(self, arguments: dict[str, Any]) -> Any:
        host = _required_host(arguments)
        plugin_key = _string_or_none(arguments.get("plugin"))
        if not plugin_key:
            raise ToolError("'plugin' is required")
        operation_id = _string_or_none(arguments.get("operation"))
        params = arguments.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise ToolError("'params' must be an object")

        # Enforce MCP policy before executing any plugin operation:
        # 1. Mutating operations are never callable through MCP.
        # 2. ssh_exec plugins must pass the exact same --allow-exec + --allow-command allowlist.
        detail = self.services.plugins.get(plugin_key)
        manifest = detail["manifest"]
        _cap, operation = find_operation(manifest, operation_id)
        if operation.get("mutating"):
            raise ToolError(
                "mutating plugin operations are disabled through MCP; use the local CLI or UI"
            )
        data_source = operation["data_source"]
        if data_source["kind"] == "ssh_exec":
            resolved_params = validate_operation_params(operation, params)
            rendered_argv = render_argv(data_source["argv"], resolved_params)
            if not self.policy.command_allowed(rendered_argv):
                raise ToolError(
                    "this plugin's remote command is not permitted by MCP policy; start the server "
                    "with --allow-exec and --allow-command covering it"
                )
        return self.services.plugins.invoke(
            host,
            plugin_key,
            operation_id=operation["id"],
            params=params,
            actor="mcp",
            allow_mutating=False,
        )

    def _test_host(self, arguments: dict[str, Any]) -> Any:
        host = _required_host(arguments)
        timeout = _bounded_int(arguments.get("timeout"), default=10, maximum=60)
        result = self.services.diagnostics.test(host, timeout=timeout)
        audit.record_probe(result, actor="mcp")
        # A check result describes reachability, never credentials.
        return {
            "ok": bool(result.get("ok")),
            "alias": result.get("alias"),
            "latency_ms": result.get("latency_ms"),
            "error_code": result.get("error_code"),
            "message": SLURM_GUIDANCE if result.get("error_code") == SLURM_JOB_REQUIRED else result.get("message"),
            **self.services.hosts.recovery(result),
        }

    def _run_command(self, arguments: dict[str, Any]) -> Any:
        host = _required_host(arguments)
        command = arguments.get("command")
        if not isinstance(command, list) or not command or not all(
            isinstance(item, str) for item in command
        ):
            raise ToolError("command must be a non-empty array of strings")
        if not self.policy.command_allowed(command):
            raise ToolDenied(
                "this command is not on the allowlist; start the server with "
                "--allow-command PATTERN covering it"
            )
        timeout = _bounded_int(arguments.get("timeout"), default=30, maximum=600)
        result = self.services.connections.execute(
            host, command, timeout=timeout, capture=True, actor="mcp"
        )
        return {
            "ok": bool(result.get("ok")),
            "alias": result.get("alias"),
            "returncode": result.get("returncode"),
            "latency_ms": result.get("latency_ms"),
            "stdout": result.get("stdout"),
            "stderr": result.get("stderr"),
            "error_code": result.get("error_code"),
            **self.services.hosts.recovery(result),
        }


# --- helpers -----------------------------------------------------------------------


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError("expected a string")
    return value or None


def _required_host(arguments: dict[str, Any]) -> str:
    value = arguments.get("host")
    if not isinstance(value, str) or not value.strip():
        raise ToolError("'host' is required")
    return value.strip()


def _required_hosts(arguments: dict[str, Any]) -> list[str]:
    value = arguments.get("hosts")
    if not isinstance(value, list) or not value:
        raise ToolError("'hosts' must be a non-empty array of aliases")
    if not all(isinstance(item, str) and item.strip() for item in value):
        raise ToolError("each entry of 'hosts' must be a non-empty string")
    return [item.strip() for item in value]


def _bounded_int(value: Any, *, default: int, maximum: int) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool):
        raise ToolError("timeout must be an integer")
    if value < 1:
        raise ToolError("timeout must be positive")
    return min(value, maximum)


# --- transport ---------------------------------------------------------------------


def serve(
    database: Database,
    *,
    policy: Policy | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Run the stdio transport until stdin closes."""
    reader = stdin if stdin is not None else sys.stdin
    writer = stdout if stdout is not None else sys.stdout
    server = McpServer(database, policy=policy)
    for line in reader:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response = _error(None, -32700, "parse error")
            writer.write(json.dumps(response, ensure_ascii=False) + "\n")
            writer.flush()
            continue
        if not isinstance(message, dict):
            response = _error(None, -32600, "invalid request")
            writer.write(json.dumps(response, ensure_ascii=False) + "\n")
            writer.flush()
            continue
        response = server.handle_message(message)
        if response is not None:
            writer.write(json.dumps(response, ensure_ascii=False) + "\n")
            writer.flush()
    return 0


# --- HTTP transport -----------------------------------------------------------------


def _constant_time_equal(left: str, right: str) -> bool:
    import hmac

    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _is_loopback_host(header: str) -> bool:
    value = header.strip().lower()
    if value.startswith("["):
        host = value[1: value.find("]")] if "]" in value else value
    else:
        host = value.rsplit(":", 1)[0] if ":" in value else value
    return host in {"127.0.0.1", "localhost", "::1"}


def make_http_server(
    database: Database,
    *,
    policy: Policy | None = None,
    token: str,
    port: int = 0,
    bind: str = "127.0.0.1",
) -> "ThreadingHTTPServer":
    """Build (but do not start) the loopback MCP listener.

    Kept separate from `serve_http` so a test can bind port 0, read the chosen
    port, and drive the real handler without racing a foreground accept loop.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    if not _is_loopback_host(f"{bind}:0"):
        raise ValidationError("the MCP HTTP listener must bind loopback (127.0.0.1)")
    if not token:
        raise ValidationError("the MCP HTTP listener needs a bearer token")
    server = McpServer(database, policy=policy)

    class Handler(BaseHTTPRequestHandler):
        server_version = f"{SERVER_NAME}/__version__"
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:  # noqa: D401 - silence stderr spam
            return

        def _reply(self, status: int, payload: dict[str, Any] | None = None) -> None:
            body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _refuse(self, status: int, message: str) -> None:
            self._reply(status, {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": message}})

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if self.path.split("?")[0] not in {"/mcp", "/"}:
                self._refuse(404, "not found")
                return
            # A browser page always sends Origin; nothing about this server should
            # be reachable from one, even with a stolen token.
            if self.headers.get("Origin"):
                self._refuse(403, "browser origins are not allowed")
                return
            if not _is_loopback_host(self.headers.get("Host", "")):
                self._refuse(403, "loopback host required")
                return
            authorization = self.headers.get("Authorization", "")
            scheme, _, presented = authorization.partition(" ")
            if scheme.lower() != "bearer" or not _constant_time_equal(presented, token):
                self._reply(401, {"error": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._refuse(400, "invalid content length")
                return
            if length <= 0 or length > 1024 * 1024:
                self._refuse(413 if length > 0 else 400, "invalid body size")
                return
            raw = self.rfile.read(length)
            try:
                message = json.loads(raw)
            except ValueError:
                self._reply(200, _error(None, -32700, "parse error"))
                return
            if isinstance(message, list):
                responses = [item for item in (server.handle_message(entry) for entry in message if isinstance(entry, dict)) if item]
                self._reply(200, responses) if responses else self._reply(202)
                return
            if not isinstance(message, dict):
                self._reply(200, _error(None, -32600, "invalid request"))
                return
            response = server.handle_message(message)
            if response is None:
                self._reply(202)
                return
            self._reply(200, response)

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            # No SSE or browse surface: this endpoint does work, it does not stream.
            self._refuse(405, "POST only")

    return ThreadingHTTPServer((bind, port), Handler)


def serve_http(
    database: Database,
    *,
    policy: Policy | None = None,
    token: str,
    port: int = 0,
    bind: str = "127.0.0.1",
    on_ready: Callable[[str], None] | None = None,
) -> int:
    """Serve MCP over loopback HTTP until interrupted."""
    server = make_http_server(database, policy=policy, token=token, port=port, bind=bind)
    host, chosen = server.server_address[0], server.server_address[1]
    if on_ready is not None:
        on_ready(f"http://{host}:{chosen}/mcp")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0
