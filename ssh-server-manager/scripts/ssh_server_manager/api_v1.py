"""Typed transport adapter; all use cases go through ApplicationServices."""
from __future__ import annotations

from typing import Any, Callable
import asyncio
import json
import queue
import threading
import uuid
from datetime import datetime, timezone
from fastapi.responses import StreamingResponse

from fastapi import APIRouter, Body, Depends, Query, Request, Response

from . import __version__, audit, task_results
from . import api_models as dto
from .application import ApplicationServices
from .credential_keys import read_snapshot
from .db import ConflictError, NotFoundError
from .local_metadata import LocalKeyBrowser, agent_metadata
from .ssh_config import SSHConfigError
from .validation import ValidationError
from .web_transfers import TRANSFER_ID_PATTERN
from .web_transfers import DisconnectWatch
from .operations import OperationContext


class NDJSONResponse(StreamingResponse):
    media_type = "application/x-ndjson"


def build_router(
    services: ApplicationServices,
    *,
    state: Any,
    browser_session: Callable,
    csrf_session: Callable,
    handlers: dict[str, Callable],
    transfer_limit: int,
) -> APIRouter:
    key_browser = LocalKeyBrowser()
    state.local_key_browser = key_browser

    async def run_owned(function: Callable, operation: OperationContext, watch: DisconnectWatch):
        from starlette.requests import ClientDisconnect
        from .operations import OperationCancelled
        try:
            return await services.operations.run_async(operation, function, watch.gone)
        except OperationCancelled:
            if watch.gone.is_set():
                raise ClientDisconnect() from None
            raise

    async def remote_read(request: Request, identifier: str, session_id: str, function: Callable, *, timeout: float = 45):
        """Watch disconnects before queueing and await owned-process cleanup."""
        host = services.database.get_server(identifier)
        async with DisconnectWatch(request) as watch:
            operation = OperationContext(host["id"], timeout, session_id=session_id, canceled=watch.cancel)
            return await run_owned(function, operation, watch)

    def probe_result(result: dict[str, Any], *, observe: bool = False):
        audit.record_probe(result, actor="web", observe=observe)
        action = "server.observe" if observe else "server.test"
        return {**result, "task": task_results.from_result(action, result, [result["alias"]])}

    async def remote_batch(request: Request, payload: dto.BulkProbeRequest, session_id: str, *, observe: bool = False):
        from .operations import OperationError
        from .ssh_runner import SSHError
        from .vault import VaultError
        from starlette.requests import ClientDisconnect
        from contextlib import suppress
        hosts = {}
        for identifier in payload.identifiers:
            host = services.database.get_server(identifier)
            hosts[host["id"]] = host
        batch_id = uuid.uuid4().hex
        function = services.diagnostics.observe if observe else services.diagnostics.test
        timeout = (payload.timeout + 5) * (6 if observe else 1) + 2
        async with DisconnectWatch(request) as watch:
            async def one(host):
                operation = OperationContext(host["id"], timeout, session_id=session_id, canceled=watch.cancel,
                                             bulk=True, batch_id=batch_id, batch_limit=payload.concurrency)
                return await run_owned(lambda: function(host["id"], timeout=payload.timeout), operation, watch)
            tasks = [asyncio.create_task(one(host)) for host in hosts.values()]
            try:
                results = await asyncio.gather(*tasks, return_exceptions=True)
            except asyncio.CancelledError:
                watch.cancel.set()
                for task in tasks:
                    task.cancel()
                with suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 8)
                raise
            if watch.cancel.is_set():
                raise ClientDisconnect()
            response = []
            for host, result in zip(hosts.values(), results):
                if not isinstance(result, BaseException):
                    response.append(result)
                elif isinstance(result, (SSHError, VaultError, ValidationError, NotFoundError, OperationError)):
                    response.append({"alias": host["alias"], "ok": False, "latency_ms": 0,
                                     "error_code": result.code if isinstance(result, OperationError) else "observation-failed" if observe else "check-failed",
                                     "message": "Host info collection failed; run diagnose for details" if observe else "Connection check failed; run diagnose for details"})
                else:
                    raise result
            return {"results": [probe_result(row, observe=observe) for row in response]}

    def clean_local_metadata(_session=Depends(browser_session)):
        state.clean()
        key_browser.clean(set(state.sessions))

    router = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(browser_session), Depends(clean_local_metadata)],
        responses={
            **{code: {"model": dto.ErrorResponse} for code in (400, 401, 403, 404, 409, 501, 502, 503, 504)},
            # HTTPStatus phrases differ between supported Python versions.
            413: {"model": dto.ErrorResponse, "description": "Content Too Large"},
            422: {"model": dto.ErrorResponse, "description": "Unprocessable Content"},
        },
    )

    @router.get("/runtime", response_model=dto.RuntimeInfo, tags=["runtime"])
    def runtime(session_data=Depends(browser_session)):
        return {
            "version": __version__,
            "csrf": session_data[1].csrf,
            "auth": state.auth.status(),
            "shell": "desktop" if state.desktop else "web",
            "capabilities": {"max_web_transfer_bytes": transfer_limit, "native_window": state.desktop},
            "session": {"expires_at": datetime.fromtimestamp(session_data[1].created_at + 12 * 60 * 60, timezone.utc).isoformat()},
            "server_time": datetime.now(timezone.utc).isoformat(),
            "vault": services.credentials.vault_metadata,
            # An unusable managed config disables every OpenSSH action below;
            # naming it once lets the UI explain that instead of failing.
            "config_problem": getattr(state, "config_problem", None),
        }

    @router.get("/operations", response_model=dto.OperationCounts, tags=["runtime"])
    def operations(session_data=Depends(browser_session)):
        return services.operations.session_snapshot(session_data[0])

    @router.get("/heartbeat", response_model=dto.HeartbeatSnapshot, tags=["hosts"])
    def heartbeat(since: str = Query(default="", max_length=64), policy_cursor: str = Query(default="", max_length=64)):
        return services.heartbeat.snapshot(since, policy_cursor)

    @router.patch("/heartbeat/policies", response_model=dto.HeartbeatPolicies, tags=["hosts"])
    def update_heartbeat_policies(payload: dto.HeartbeatPolicyUpdate, _session=Depends(csrf_session)):
        return services.heartbeat.configure_hosts(
            payload.host_ids, payload.changes.model_dump(exclude_unset=True),
            policy_cursor=payload.policy_cursor, actor="web",
        )

    @router.get("/heartbeat/alerts", response_model=dto.HeartbeatAlerts, tags=["hosts"])
    def heartbeat_alerts():
        return services.heartbeat.alerts()

    @router.put("/heartbeat/alerts", response_model=dto.HeartbeatAlerts, tags=["hosts"])
    def set_heartbeat_alerts(payload: dto.HeartbeatAlertSettings, _session=Depends(csrf_session)):
        return services.heartbeat.configure_alerts(**payload.model_dump(), actor="web")

    @router.post("/heartbeat/start", response_model=dto.HeartbeatStatus, tags=["hosts"])
    def start_heartbeat(payload: dto.HeartbeatStart, _session=Depends(csrf_session)):
        return services.heartbeat.start(**payload.model_dump(), actor="web")

    @router.post("/heartbeat/stop", response_model=dto.HeartbeatStatus, tags=["hosts"])
    def stop_heartbeat(payload: dto.HeartbeatStop, _session=Depends(csrf_session)):
        return services.heartbeat.stop(started_at=payload.started_at, actor="web")

    @router.get("/heartbeat/autostart", response_model=dto.HeartbeatAutostartStatus, tags=["hosts"])
    def heartbeat_autostart():
        return services.heartbeat_autostart.status()

    @router.put("/heartbeat/autostart", response_model=dto.HeartbeatAutostartStatus, tags=["hosts"])
    def set_heartbeat_autostart(payload: dto.HeartbeatAutostartUpdate, _session=Depends(csrf_session)):
        return services.heartbeat_autostart.configure(**payload.model_dump(), actor="web")

    @router.get("/hosts", response_model=list[dto.Host], tags=["hosts"])
    def hosts(query: str | None = None, tag: str | None = None):
        return services.hosts.list(query=query, tag=tag)

    @router.put("/hosts/tags", response_model=dto.TagResult, tags=["hosts"])
    def replace_host_tags(payload: dto.ReplaceHostTags, _session=Depends(csrf_session)):
        return services.database.replace_server_tags([host.model_dump() for host in payload.hosts], payload.tags)

    @router.post("/hosts/test", response_model=dto.BulkTestResult, tags=["diagnostics"])
    async def test_hosts(request: Request, payload: dto.BulkProbeRequest, session_data=Depends(csrf_session)):
        return await remote_batch(request, payload, session_data[0])

    @router.post("/hosts/observe", response_model=dto.BulkTestResult, tags=["diagnostics"])
    async def observe_hosts(request: Request, payload: dto.BulkProbeRequest, session_data=Depends(csrf_session)):
        return await remote_batch(request, payload, session_data[0], observe=True)

    @router.get("/hosts/{identifier}", response_model=dto.Host, tags=["hosts"])
    def host(identifier: str):
        return services.hosts.get(identifier)

    @router.get("/hosts/{identifier}/workspace", response_model=dto.Workspace, tags=["hosts"])
    def workspace(identifier: str):
        return services.hosts.workspace(identifier)

    @router.get("/hosts/{identifier}/route", response_model=dto.HostRoute, tags=["hosts"])
    def route(identifier: str):
        return services.hosts.route(identifier)

    @router.post("/hosts", response_model=dto.Host, status_code=201, tags=["hosts"])
    def create_host(payload: dto.HostCreate, _session=Depends(csrf_session)):
        return services.hosts.create(**payload.model_dump())

    # Partial update only; PUT is deliberately absent because it would promise
    # full-replacement semantics the core does not implement.
    @router.patch("/hosts/{identifier}", response_model=dto.Host, tags=["hosts"])
    def update_host(identifier: str, payload: dto.HostUpdate, _session=Depends(csrf_session)):
        return services.hosts.update(identifier, **payload.model_dump(exclude_unset=True))

    @router.delete("/hosts/{identifier}", response_model=dto.Host, tags=["hosts"])
    def delete_host(identifier: str, _session=Depends(csrf_session)):
        return services.hosts.delete(identifier, actor="web")

    @router.put("/hosts/{identifier}/default", response_model=dto.Host, tags=["hosts"])
    def default_host(identifier: str, payload: dto.DefaultHostUpdate, _session=Depends(csrf_session)):
        host = services.hosts.get(identifier)
        services.hosts.select_target(
            host["id"] if payload.enabled else None,
            expected_id=None if payload.enabled else host["id"], actor="web",
        )
        return services.hosts.get(host["id"])

    @router.put("/hosts/{identifier}/notes", response_model=dto.Host, tags=["hosts"])
    def notes(identifier: str, payload: dto.NotesUpdate, _session=Depends(csrf_session)):
        return services.hosts.notes(identifier, payload.text, mode=payload.mode)

    @router.post("/hosts/{identifier}/test", response_model=dto.TestResult, tags=["diagnostics"])
    async def test(identifier: str, request: Request, payload: dto.ProbeRequest | None = None, session_data=Depends(csrf_session)):
        timeout = payload.timeout if payload else 8
        result = await remote_read(request, identifier, session_data[0],
                                   lambda: services.diagnostics.test(identifier, timeout=timeout), timeout=timeout + 7)
        return probe_result(result)

    @router.post("/hosts/{identifier}/observe", response_model=dto.TestResult, tags=["diagnostics"])
    async def observe(identifier: str, request: Request, payload: dto.ProbeRequest | None = None, session_data=Depends(csrf_session)):
        timeout = payload.timeout if payload else 8
        result = await remote_read(request, identifier, session_data[0],
                                   lambda: services.diagnostics.observe(identifier, timeout=timeout), timeout=(timeout + 5) * 6 + 2)
        return probe_result(result, observe=True)

    @router.post("/hosts/{identifier}/diagnose", response_model=dto.Diagnosis, tags=["diagnostics"])
    async def diagnose(identifier: str, request: Request, payload: dto.ProbeRequest | None = None, session_data=Depends(csrf_session)):
        timeout = payload.timeout if payload else 8
        return await remote_read(request, identifier, session_data[0],
                                 lambda: services.diagnostics.diagnose(identifier, timeout=timeout), timeout=(timeout + 5) * 8 + 2)

    @router.get("/hosts/{identifier}/files", response_model=dto.DirectoryListing, tags=["files"])
    async def files(identifier: str, request: Request, path: str | None = None, name_filter: str | None = None,
                    session_data=Depends(browser_session)):
        if getattr(state, "config_problem", None):
            raise SSHConfigError(state.config_problem)
        # The UI paints this listing and then asks for metadata, so it must not
        # pay for the probe twice; a caller without a second request (the CLI)
        # keeps the one-request behaviour through services.files directly.
        return await remote_read(request, identifier, session_data[0],
                                 lambda: services.files.list_directory(identifier, path, name_filter=name_filter, enrich=False))

    # Split out of the listing so a folder paints from SFTP before paying for a
    # second remote round trip. Each claim repeats the SFTP facts the caller is
    # enriching, so the probe still refuses a shell namespace that disagrees.
    @router.post("/hosts/{identifier}/files/metadata", response_model=dto.DirectoryEnrichment, tags=["files"])
    async def files_metadata(identifier: str, request: Request, payload: dto.DirectoryEnrichmentRequest,
                             session_data=Depends(csrf_session)):
        if getattr(state, "config_problem", None):
            raise SSHConfigError(state.config_problem)
        claims = [entry.model_dump() for entry in payload.entries]
        result = await remote_read(request, identifier, session_data[0],
                                   lambda: services.files.enrich_directory(identifier, payload.path, claims))
        return {"path": payload.path, "entries": result.get("entries", {})}

    # Both transfers take a slot first; a full queue answers 503 at once.
    transfer_busy = {503: {"model": dto.ErrorResponse, "description": "Service Unavailable"}}
    transfer_query = Query(
        None, pattern=TRANSFER_ID_PATTERN,
        description="Client-chosen id; GET /transfers/{transfer_id} reports host-side progress while this request runs.",
    )

    @router.post(
        "/hosts/{identifier}/download", response_class=Response, tags=["files"],
        responses={
            200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}},
            **transfer_busy,
        },
    )
    async def download(
        identifier: str, payload: dto.DownloadRequest, request: Request,
        session_data=Depends(csrf_session), transfer_id: str | None = transfer_query,
    ):
        return await handlers["download"](
            identifier, request, payload.model_dump(), session_data=session_data, transfer_id=transfer_id,
        )

    # The body is declared here rather than as File/Form parameters: FastAPI
    # would spool the whole multipart body before any dependency ran. The
    # handler authenticates, takes a transfer slot, then streams the body.
    @router.post(
        "/hosts/{identifier}/upload", response_model=dto.TransferResult, tags=["files"],
        responses=transfer_busy,
        openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
            "type": "object", "title": "UploadForm", "required": ["file", "path"],
            "properties": {
                "file": {"type": "string", "contentMediaType": "application/octet-stream", "title": "File"},
                "path": {"type": "string", "title": "Path"},
                "overwrite": {"type": "boolean", "default": False, "title": "Overwrite"},
            },
        }}}}},
    )
    async def upload(
        identifier: str, request: Request,
        session_data=Depends(csrf_session), transfer_id: str | None = transfer_query,
    ):
        return await handlers["upload"](identifier, request, session_data=session_data, transfer_id=transfer_id)

    # Host-side progress of a transfer this session started with transfer_id.
    # It exists only while that request runs; afterwards the answer is 404.
    @router.get("/transfers/{transfer_id}", response_model=dto.TransferProgress, tags=["files"])
    def transfer_progress(transfer_id: str, session_data=Depends(browser_session)):
        snapshot = state.progress.read(session_data[0], transfer_id)
        if snapshot is None:
            raise NotFoundError("no transfer with this id is running")
        return snapshot

    @router.get("/hosts/{identifier}/paths", response_model=list[dto.SavedPath], tags=["paths"])
    def paths(identifier: str):
        return services.files.list_paths(identifier)

    @router.post("/hosts/{identifier}/paths", response_model=dto.SavedPath, status_code=201, tags=["paths"])
    def create_path(identifier: str, payload: dto.PathCreate, _session=Depends(csrf_session)):
        return services.files.create_path(identifier, **payload.model_dump())

    @router.put("/hosts/{identifier}/paths", response_model=list[dto.SavedPath], tags=["paths"])
    def replace_paths(identifier: str, payload: dto.PathsReplace, _session=Depends(csrf_session)):
        return services.files.replace_paths(identifier, payload.model_dump()["paths"])

    @router.patch("/hosts/{identifier}/paths/{path_id}", response_model=dto.SavedPath, tags=["paths"])
    def update_path(identifier: str, path_id: str, payload: dto.PathUpdate, _session=Depends(csrf_session)):
        return services.files.update_path(identifier, path_id, **payload.model_dump(exclude_unset=True))

    @router.post("/hosts/{identifier}/paths/{path_id}/used", response_model=dto.SavedPath, tags=["paths"])
    def touch_path(identifier: str, path_id: str, _session=Depends(csrf_session)):
        return services.files.touch_path(identifier, path_id)

    @router.delete("/hosts/{identifier}/paths/{path_id}", response_model=dto.SavedPath, tags=["paths"])
    def delete_path(identifier: str, path_id: str, _session=Depends(csrf_session)):
        return services.files.delete_path(identifier, path_id)

    @router.get("/tunnels", response_model=list[dto.Tunnel], tags=["tunnels"])
    def tunnels(host: str | None = None):
        """Saved forwarding profiles plus whether this machine runs each one.

        Reads local metadata and the process table only: opening the Ports page
        must never connect to a host or touch the vault.
        """
        return services.tunnels.list(host)

    @router.get("/audit", response_model=dto.AuditLog, tags=["audit"])
    def audit_log(
        limit: int = 50,
        alias: str | None = None,
        event: list[str] | None = Query(default=None),
        since: str | None = None,
        outcome: dto.AuditOutcome | None = None,
    ):
        """The local, append-only record of privileged actions, newest first.

        Read-only by design: the browser can look at history but never rewrite or
        delete it, and no event contains a secret value.
        """
        return services.audit.list(limit=limit, alias=alias, events=event, since=since, result=outcome)

    @router.get("/credentials", response_model=list[dto.Credential], tags=["credentials"])
    def credentials():
        return services.credentials.list()

    def expected_revision(session_id: str, token: str | None, key_path: str) -> str | None:
        if token is None:
            return None
        snapshot = read_snapshot(key_path)
        return key_browser.expected_revision(session_id, token, str(snapshot.path))

    @router.post("/credentials/key/inspect", response_model=dto.KeyInspection, tags=["credentials"])
    def inspect_key(payload: dto.KeyInspectRequest, response: Response, session_data=Depends(csrf_session)):
        response.headers["Cache-Control"] = "no-store"
        metadata, revision = services.credentials.inspect_key(payload.key_path)
        return {"key_metadata": metadata, "key_revision": key_browser.revision(session_data[0], metadata["path"], revision)}

    @router.post("/credentials/key/validate", response_model=dto.KeyInspection, tags=["credentials"])
    def validate_key(payload: dto.KeyValidateRequest, response: Response, session_data=Depends(csrf_session)):
        response.headers["Cache-Control"] = "no-store"
        metadata, revision = services.credentials.inspect_key(payload.key_path,
            passphrase=payload.passphrase.get_secret_value() if payload.passphrase else None,
            credential_id=payload.credential_id, use_stored_passphrase=payload.use_stored_passphrase,
            expected_key_revision=expected_revision(session_data[0], payload.expected_key_revision, payload.key_path))
        if metadata["status"] != "valid":
            raise ValidationError("private key requires a passphrase before it can be validated")
        return {"key_metadata": metadata, "key_revision": key_browser.revision(session_data[0], metadata["path"], revision)}

    @router.post("/local/key-browser/scopes", response_model=dto.KeyBrowserScope, tags=["local"])
    def key_browser_scope(payload: dto.KeyBrowserScopeRequest, response: Response, session_data=Depends(csrf_session)):
        response.headers["Cache-Control"] = "no-store"
        return key_browser.scope(session_data[0], payload.root_path)

    @router.post("/local/key-browser/list", response_model=dto.KeyBrowserListing, tags=["local"])
    def key_browser_list(payload: dto.KeyBrowserListRequest, response: Response, session_data=Depends(csrf_session)):
        response.headers["Cache-Control"] = "no-store"
        return key_browser.list(session_data[0], payload.scope_id, payload.path, payload.offset)

    @router.get("/local/ssh-agent", response_model=dto.AgentMetadata, tags=["local"])
    def ssh_agent(response: Response):
        response.headers["Cache-Control"] = "no-store"
        return agent_metadata()

    @router.get("/credential-deletions", response_model=list[dto.CredentialDeletion], tags=["credentials"])
    def credential_deletions(pending: bool = False):
        return services.credentials.deletions(pending=pending)

    def deletion_response(operation: dict, response: Response):
        response.status_code = 202 if operation["cleanup_pending"] else 200
        response.headers["Cache-Control"] = "no-store"
        # Revocation applies to every browser session, including another tab.
        for session in list(state.sessions.values()):
            session.reveal_grants.pop(operation["credential_id"], None)
        return operation

    @router.post("/credential-deletions/{operation_id}/retry", response_model=dto.CredentialDeletion,
                 responses={202: {"model": dto.CredentialDeletion}}, tags=["credentials"])
    def retry_deletion(operation_id: str, response: Response, _session=Depends(csrf_session)):
        return deletion_response(services.credentials.retry_deletion(operation_id), response)

    @router.get("/credentials/{identifier}", response_model=dto.Credential, tags=["credentials"])
    def credential(identifier: str):
        return services.credentials.get(identifier)

    @router.post("/credentials", response_model=dto.Credential, status_code=201, tags=["credentials"])
    def create_credential(payload: dto.CredentialCreate, _session=Depends(csrf_session)):
        if isinstance(payload, dto.PasswordCreate):
            return services.credentials.create_password(payload.label, payload.secret.get_secret_value())
        if isinstance(payload, dto.KeyCreate):
            return services.credentials.create_key(
                payload.label, payload.key_path,
                payload.passphrase.get_secret_value() if payload.passphrase else None,
                expected_key_revision=expected_revision(_session[0], payload.expected_key_revision, payload.key_path),
            )
        return services.credentials.create_agent(payload.label)

    @router.patch("/credentials/{identifier}", response_model=dto.Credential, tags=["credentials"])
    def update_credential(identifier: str, payload: dto.CredentialUpdate, _session=Depends(csrf_session)):
        changes = payload.model_dump(exclude_unset=True)
        for field in ("secret", "passphrase"):
            value = getattr(payload, field)
            if value is not None:
                changes[field] = value.get_secret_value()
        if payload.expected_key_revision is not None:
            credential = services.credentials.get(identifier)
            changes["expected_key_revision"] = expected_revision(_session[0], payload.expected_key_revision,
                payload.key_path if payload.key_path is not None else credential["key_path"])
        return services.credentials.update(identifier, **changes)

    @router.get("/credentials/{identifier}/deletion-preview", response_model=dto.CredentialDeletionPreview, tags=["credentials"])
    def deletion_preview(identifier: str):
        return services.credentials.deletion_preview(identifier)

    @router.post("/credentials/{identifier}/detach-delete", response_model=dto.CredentialDeletion,
                 responses={202: {"model": dto.CredentialDeletion}}, tags=["credentials"])
    def detach_delete(identifier: str, payload: dto.CredentialDetachDelete, response: Response, _session=Depends(csrf_session)):
        return deletion_response(services.credentials.detach_delete(identifier, **payload.model_dump()), response)

    @router.delete("/credentials/{identifier}", response_model=dto.CredentialDeleteResult,
                 responses={202: {"model": dto.CredentialDeleteResult}}, tags=["credentials"])
    def delete_credential(identifier: str, response: Response, _session=Depends(csrf_session)):
        result = services.credentials.delete(identifier)
        deletion_response(services.credentials.database.get_credential_deletion(result["operation_id"]), response)
        return result

    @router.get("/credentials/{identifier}/tests", response_model=list[dto.CredentialProbeResult], tags=["credentials"])
    def credential_tests(identifier: str):
        return services.credentials.tests(identifier)

    @router.post("/credentials/{identifier}/test", response_class=NDJSONResponse,
                 response_model=dto.CredentialProbeStage | dto.CredentialProbeEvent, tags=["credentials"],
                 responses={200: {"description": "Newline-delimited stage events followed by one result event"}})
    async def credential_test(identifier: str, payload: dto.CredentialProbeRequest, _session=Depends(csrf_session)):
        credential = services.credentials.get(identifier)
        host = services.hosts.get(payload.host_id)
        cancelled = threading.Event()
        events = queue.Queue(maxsize=256)
        sentinel = object()

        def emit(event):
            while not cancelled.is_set():
                try:
                    events.put(event, timeout=0.1)
                    return
                except queue.Full:
                    continue

        def run():
            try:
                # One worker owns the generator and lock throughout its life.
                for event in services.credentials.test_stream(credential["id"], host["id"],
                        timeout=payload.timeout, cancel_event=cancelled):
                    emit(event)
            except Exception:
                result = {"ok": False, "error_code": "probe_unavailable", "message": "Credential test could not complete",
                    "latency_ms": 0, "checked_at": datetime.now(timezone.utc).isoformat(), "host_id": host["id"],
                    "host_alias": host["alias"], "credential_id": credential["id"], "method": None, "stages": []}
                emit({"type": "result", "result": result})
            finally:
                emit(sentinel)

        async def stream():
            worker = threading.Thread(target=run, name="ssm-credential-test", daemon=True)
            worker.start()
            try:
                while True:
                    try:
                        event = await asyncio.to_thread(events.get, True, 0.25)
                    except queue.Empty:
                        continue
                    if event is sentinel:
                        break
                    model = dto.CredentialProbeEvent if event["type"] == "result" else dto.CredentialProbeStage
                    yield json.dumps(model.model_validate(event).model_dump(exclude_none=True)) + "\n"
            finally:
                cancelled.set()
        return StreamingResponse(stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @router.get("/contexts", response_model=list[dto.Context], tags=["contexts"])
    def contexts():
        return services.contexts.list()

    @router.post("/contexts", response_model=dto.Context, status_code=201, tags=["contexts"])
    def create_context(payload: dto.ContextCreate, _session=Depends(csrf_session)):
        return services.contexts.create(payload.name, server_ids=payload.server_ids)

    # Context names may contain spaces and slashes; clients percent-encode the
    # name as one path segment, and the path converter accepts decoded slashes.
    @router.patch("/contexts/{name:path}", response_model=dto.Context, tags=["contexts"])
    def update_context(name: str, payload: dto.ContextUpdate, _session=Depends(csrf_session)):
        return services.contexts.update(name, new_name=payload.new_name, server_ids=payload.server_ids)

    @router.delete("/contexts/{name:path}", response_model=dto.ContextRemoved, tags=["contexts"])
    def delete_context(name: str, _session=Depends(csrf_session)):
        return services.contexts.delete(name)

    @router.get("/skills", response_model=list[dto.Skill], tags=["skills"])
    def skills(server: str | None = None):
        return services.skills.list(server)

    @router.get("/skills/discover", response_model=dto.SkillDiscovery, tags=["skills"])
    def discover():
        return services.skills.discover()

    @router.post("/skills", response_model=dto.Skill, status_code=201, tags=["skills"])
    def register_skill(payload: dto.SkillRegister, _session=Depends(csrf_session)):
        return services.skills.register(payload.path, server_identifiers=payload.server_ids)

    @router.post("/skills/{identifier}/refresh", response_model=dto.Skill, tags=["skills"])
    def refresh_skill(identifier: str, payload: dto.SkillRefresh | None = None, _session=Depends(csrf_session)):
        return services.skills.refresh(identifier, path=payload.path if payload else None)

    @router.put("/skills/{identifier}/servers", response_model=dto.Skill, tags=["skills"])
    def skill_servers(identifier: str, payload: dto.ServerBindings, _session=Depends(csrf_session)):
        return services.skills.set_servers(identifier, payload.server_ids)

    @router.put("/hosts/{identifier}/skills", response_model=list[dto.Skill], tags=["skills"])
    def host_skills(identifier: str, payload: dto.SkillBindings, _session=Depends(csrf_session)):
        return services.skills.set_server_skills(identifier, payload.skill_ids)

    @router.delete("/skills/{identifier}", response_model=dto.Skill, tags=["skills"])
    def delete_skill(identifier: str, _session=Depends(csrf_session)):
        return services.skills.delete(identifier)

    # --- plugins & file preview -------------------------------------------------

    @router.get("/plugins", response_model=list[dto.PluginSummary], tags=["plugins"])
    def list_plugins(server: str | None = None, origin: str | None = None, include_drafts: bool = True):
        return services.plugins.list(server_identifier=server, origin=origin, include_drafts=include_drafts)

    @router.get("/plugins/catalog", response_model=list[dto.OfficialPluginCatalogItem], tags=["plugins"])
    def plugin_catalog():
        return services.plugins.official_catalog()

    @router.post("/plugins/discover", response_model=dto.PluginDiscovery, tags=["plugins"])
    def discover_plugins(_session=Depends(csrf_session)):
        return services.plugins.discover(register=True)

    @router.post("/plugins/install", response_model=dto.PluginDetail, status_code=201, tags=["plugins"])
    def install_plugin(payload: dto.PluginInstallRequest, _session=Depends(csrf_session)):
        return services.plugins.install_official(payload.plugin_key)

    @router.post("/plugins/resolve", response_model=dto.PluginResolution, tags=["plugins"])
    def resolve_plugins(payload: dto.PluginResolveRequest, _session=Depends(csrf_session)):
        return services.plugins.resolve(
            server_identifiers=payload.server_ids,
            filename=payload.filename,
            size_bytes=payload.size_bytes,
            mime_type=payload.mime_type,
            capability=payload.capability,
        )

    @router.post("/plugins/prune-drafts", response_model=dto.PluginPruneResult, tags=["plugins"])
    def prune_plugin_drafts(include_all: bool = False, _session=Depends(csrf_session)):
        return services.plugins.prune_drafts(include_all=include_all)

    @router.get("/plugins/{key}", response_model=dto.PluginDetail, tags=["plugins"])
    def get_plugin(key: str):
        return services.plugins.get(key)

    @router.post("/plugins/{key}/verify", response_model=dto.PluginVerification, tags=["plugins"])
    def verify_plugin(key: str, _session=Depends(csrf_session)):
        return services.plugins.verify(key)

    @router.post("/plugins/{key}/approve", response_model=dto.PluginDetail, tags=["plugins"])
    def approve_plugin(key: str, payload: dto.PluginApproveRequest | None = None, _session=Depends(csrf_session)):
        return services.plugins.approve(
            key,
            expected_sha256=payload.expected_sha256 if payload else None,
            actor="web",
        )

    @router.post("/plugins/{key}/promote", response_model=dto.PluginDetail, tags=["plugins"])
    def promote_plugin(key: str, _session=Depends(csrf_session)):
        return services.plugins.promote(key, actor="web")

    @router.put("/plugins/{key}/state", response_model=dto.PluginDetail, tags=["plugins"])
    def update_plugin_state(key: str, payload: dto.PluginStateUpdate, _session=Depends(csrf_session)):
        return services.plugins.set_enabled(key, payload.enabled)

    @router.put("/plugins/{key}/servers", response_model=dto.PluginDetail, tags=["plugins"])
    def plugin_servers(key: str, payload: dto.ServerBindings, _session=Depends(csrf_session)):
        return services.plugins.set_plugin_servers(key, payload.server_ids)

    @router.post("/plugins/{key}/deps/install", response_model=dto.PluginDepsReport, tags=["plugins"])
    async def install_plugin_deps(key: str, _session=Depends(csrf_session)):
        return await asyncio.to_thread(services.plugins.deps_install, key)

    @router.delete("/plugins/{key}", response_model=dto.PluginSummary, tags=["plugins"])
    def delete_plugin(key: str, delete_files: bool = False, _session=Depends(csrf_session)):
        return services.plugins.remove(key, delete_files=delete_files)

    @router.put("/hosts/{identifier}/plugins", response_model=list[dto.PluginSummary], tags=["plugins"])
    def host_plugins(identifier: str, payload: dto.PluginBindings, _session=Depends(csrf_session)):
        return services.plugins.set_server_plugins(identifier, payload.plugin_ids)

    @router.post(
        "/hosts/{identifier}/files/preview",
        response_model=dto.PluginViewResponse,
        tags=["files", "plugins"],
        responses=transfer_busy,
    )
    async def preview_file(
        identifier: str,
        payload: dto.FilePreviewRequest,
        request: Request,
        _session=Depends(csrf_session),
    ):
        return await handlers["preview_file"](identifier, request, payload.model_dump())

    @router.post(
        "/hosts/{identifier}/plugins/{key}/invoke",
        response_model=dto.PluginViewResponse,
        tags=["plugins"],
    )
    async def invoke_plugin(
        identifier: str,
        key: str,
        request: Request,
        payload: dto.PluginInvokeRequest | None = None,
        _session=Depends(csrf_session),
    ):
        return await handlers["invoke_plugin"](
            identifier,
            key,
            request,
            payload.model_dump() if payload is not None else {},
        )

    @router.post("/import/preview", response_model=dto.ImportPreview, tags=["import"])
    def import_preview(payload: dto.ImportRequest | None = None, _session=Depends(csrf_session)):
        return services.imports.preview(config=payload.config if payload else None)

    @router.post("/import/apply", response_model=dto.ImportResult, tags=["import"])
    def import_apply(payload: dto.ImportRequest, _session=Depends(csrf_session)):
        preview = services.imports.preview(config=payload.config)
        if payload.expected_revision is not None and preview["revision"] != payload.expected_revision:
            raise ConflictError("The import plan changed. Preview again and review the affected hosts.")
        return services.imports.apply(preview, overwrite=payload.overwrite)

    @router.post("/auth/master/enroll", response_model=dto.AuthResult, tags=["auth"])
    async def master_enroll(payload: dto.MasterEnroll, session_data=Depends(csrf_session)):
        return await handlers["master_enroll"]({"password": payload.password.get_secret_value()}, session_data)

    @router.post("/auth/master/verify", response_model=dto.AuthResult, tags=["auth"])
    async def master_verify(payload: dto.MasterVerify, session_data=Depends(csrf_session)):
        return await handlers["master_verify"](
            {"password": payload.password.get_secret_value(), "credential_id": payload.credential_id}, session_data,
        )

    # WebAuthn response/options are standard JSON documents supplied by the
    # existing WebAuthn implementation; their algorithm-specific fields vary.
    @router.post("/auth/passkey/register/options", response_model=dict[str, Any], tags=["auth"])
    async def register_options(session_data=Depends(csrf_session)):
        return await handlers["register_options"](session_data)

    @router.post("/auth/passkey/register/verify", response_model=dto.AuthResult, tags=["auth"])
    async def register_verify(payload: dict[str, Any] = Body(...), session_data=Depends(csrf_session)):
        return await handlers["register_verify"](payload, session_data)

    @router.post("/auth/reveal/options", response_model=dict[str, Any], tags=["auth"])
    async def reveal_options(payload: dto.RevealOptions, session_data=Depends(csrf_session)):
        return await handlers["reveal_options"](payload.model_dump(), session_data)

    @router.post("/auth/reveal/verify", response_model=dto.AuthResult, tags=["auth"])
    async def reveal_verify(payload: dto.RevealVerify, session_data=Depends(csrf_session)):
        return await handlers["reveal_verify"](payload.model_dump(), session_data)

    @router.post("/credentials/{identifier}/reveal", response_model=dto.RevealedSecret, tags=["auth"])
    async def reveal(identifier: str, session_data=Depends(csrf_session)):
        # Reuse the same grant store as legacy; consuming through either route
        # makes the grant unavailable to the other route.
        response = await handlers["reveal"](identifier, session_data)
        return dto.RevealedSecret.model_validate_json(response.body)

    return router
