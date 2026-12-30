"""Private, one-window backend. The only stdout frame is the listening port."""
from __future__ import annotations

from contextlib import asynccontextmanager
import os
import re
import socket
import sys
import threading

import uvicorn

from ssh_server_manager import __version__
from ssh_server_manager.db import Database
from ssh_server_manager.paths import database_path
from ssh_server_manager.webapp import create_app


def main() -> int:
    # The native parent generates the one-time proof. No URL file, browser
    # runtime record, argv, environment variable or stdout carries it.
    hello = sys.stdin.buffer.readline(128)
    match = re.fullmatch(rb"([0-9]+\.[0-9]+\.[0-9]+) ([0-9a-f]{64})\n", hello)
    if not match or match[1].decode() != __version__:
        return 2
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        app = create_app(Database(database_path()), launch_token=match[2].decode(), port=port, desktop=True)
        lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def ready(application):
            async with lifespan(application):
                print(port, flush=True)
                yield

        app.router.lifespan_context = ready
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=port, access_log=False,
            log_level="critical", proxy_headers=False, timeout_graceful_shutdown=3,
        ))

        def watch_owner():
            # EOF on quit, failed startup and parent crashes. Never signal an
            # unrelated browser UI, heartbeat worker or process from a pid file.
            try:
                os.read(sys.stdin.fileno(), 1)
            finally:
                server.should_exit = True

        threading.Thread(target=watch_owner, daemon=True).start()
        server.run(sockets=[listener])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
