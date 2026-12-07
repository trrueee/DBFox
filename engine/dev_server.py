from __future__ import annotations

import os
import sys
import socket
from pathlib import Path

import uvicorn

from engine import __version__
from engine.json_codec import dumps
from engine.product_modules import PRODUCT_MODULE_DIRS, PRODUCT_MODULE_ROOT

ENGINE_DIR = Path(__file__).resolve().parent
ENGINE_HOST = "127.0.0.1"
ENGINE_PORT = int(os.environ.get("DBFOX_ENGINE_PORT", "18625"))
ENGINE_PROTOCOL_VERSION = 1
ENGINE_CAPABILITIES = ["http", "sse", "problem-details"]

_RELOAD_EXCLUDES = [
    "**/__pycache__/**",
    "**/.pytest_cache/**",
    "**/.codegraph/**",
]


def is_frozen_runtime() -> bool:
    return getattr(sys, "frozen", False)


def default_reload_enabled() -> bool:
    return not is_frozen_runtime()


def bind_engine_socket(port: int) -> tuple[socket.socket, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((ENGINE_HOST, port))
    sock.listen(socket.SOMAXCONN)
    return sock, int(sock.getsockname()[1])


def _emit_engine_ready(port: int) -> None:
    print(
        "DBFOX_ENGINE_READY "
        + dumps(
            {
                "port": port,
                "protocolVersion": ENGINE_PROTOCOL_VERSION,
                "serverInfo": {"name": "dbfox-engine", "version": __version__},
                "capabilities": ENGINE_CAPABILITIES,
            }
        ),
        flush=True,
    )


def run_engine_server(*, reload: bool | None = None) -> None:
    """Start the local engine and watch its built-in backend sources in development."""
    # When built with --noconsole (Windows GUI subsystem), sys.stdout / sys.stderr
    # are None and uvicorn's logging layer crashes.  Give them a harmless fallback.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")

    if reload is None:
        reload = default_reload_enabled()
    port = int(os.environ.get("DBFOX_ENGINE_PORT", str(ENGINE_PORT)))

    if reload:
        uvicorn.run(
            "engine.main:app",
            host=ENGINE_HOST,
            port=port,
            reload=True,
            reload_dirs=[
                str(ENGINE_DIR),
                *(str(PRODUCT_MODULE_ROOT / name) for name in PRODUCT_MODULE_DIRS),
            ],
            reload_includes=["*.py", "manifest.template.json"],
            reload_excludes=_RELOAD_EXCLUDES,
        )
        return

    from engine.main import app

    sock, actual_port = bind_engine_socket(port)
    os.environ["DBFOX_ENGINE_PORT"] = str(actual_port)
    _emit_engine_ready(actual_port)

    config = uvicorn.Config(app, host=ENGINE_HOST, port=actual_port)
    server = uvicorn.Server(config)
    server.run(sockets=[sock])


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="DBFox local engine dev server")
    parser.add_argument(
        "--reload",
        action=argparse.BooleanOptionalAction,
        default=default_reload_enabled(),
        help="Watch engine/*.py and auto-restart on save (default: on in dev)",
    )
    args = parser.parse_args()
    run_engine_server(reload=args.reload)
