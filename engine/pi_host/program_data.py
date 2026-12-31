"""A loopback data channel owned by one confirmed Pi shell invocation."""
from __future__ import annotations

import json
import secrets
import select
import socket
import socketserver
import struct
from contextlib import suppress
from hashlib import sha256
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from pydantic import ValidationError

from engine.agent.resource_refs import resource_refs_for_run
from engine.agent.repositories.run import RunRepository
from engine.errors import ToolInputError
from engine.pi_host.arrow_stream import encode
from engine.pi_host.interaction import confirm
from engine.tools.runtime.context import ToolRunContext


DATABASE = "dbfox.data.database"
WORKSPACE = "dbfox.workspace.root"


class _Sink:
    closed = False

    def __init__(self, sock):
        self.sock = sock
        self.offset = 0

    def writable(self):
        return True

    def tell(self):
        return self.offset

    def flush(self):
        pass

    def write(self, data):
        data = memoryview(data).cast("B")
        for i in range(0, len(data), 65536):
            part = data[i:i+65536]
            self.sock.sendall(struct.pack("!I", len(part)))
            self.sock.sendall(part)
        self.offset += len(data)
        return len(data)


class _Request(socketserver.StreamRequestHandler):
    def handle(self):
        channel = self.server.channel
        self.request.settimeout(10)
        try:
            raw = self.rfile.readline(1_048_576)
            request = json.loads(raw)
            if not isinstance(request, dict) or not secrets.compare_digest(
                    str(request.pop("token", "")).encode(), channel.token.encode()):
                return
        except (OSError, ValueError, TypeError, RecursionError):
            return
        self.request.settimeout(None)
        invocation = uuid4().hex
        done = Event()
        cancelled = Event()

        def watch():
            next_check = monotonic() + 1
            while not done.wait(0.1):
                try:
                    if not channel.stopped.is_set() and not select.select([self.request], [], [], 0)[0]:
                        if channel.alive():
                            if monotonic() >= next_check:
                                channel.check()
                                next_check = monotonic() + 1
                            continue
                except Exception:
                    pass
                cancelled.set()
                with suppress(OSError):
                    self.request.shutdown(socket.SHUT_RDWR)
                channel.tools["query_data"].cancel(invocation)
                break

        monitor = Thread(target=watch, daemon=True)
        monitor.start()
        try:
            channel.read(request, _Sink(self.request), invocation, cancelled)
            if not cancelled.is_set():
                self.request.sendall(struct.pack("!I", 0))
        except Exception as exc:
            # Never forward DBAPI exceptions, credentials, row excerpts or local paths.
            reason = "Query failed or a column changed type. Check schema and use explicit casts."
            if isinstance(exc, ToolInputError):
                reason = str(exc)
            elif isinstance(exc, ValidationError):
                reason = "Invalid metadata request. Check terms, cursor and source count."
            elif isinstance(exc, TimeoutError):
                reason = "Database timeout. No complete result was delivered."
            with suppress(OSError):
                self.request.sendall(b"\xff" * 4 + reason.encode("utf8")[:2048])
        finally:
            done.set()
            monitor.join()


class ProgramData:
    def __init__(self, harness, host, run_id, tools):
        self.harness, self.host, self.run_id = harness, host, run_id
        self.stopped = Event()
        # Only fingerprints of SQL inputs, never file paths from the child or
        # purported results parsed from its stdout.
        self.completed_sql: set[str] = set()
        self.server = None
        self.token = secrets.token_hex(32)
        owners = {item.dlc_id for item in harness.snapshot.active_dlcs if item.builtin}
        allowed = {item.name for item in tools.tools}
        self.tools = {
            item.tool.name: item.tool for item in harness.snapshot.tools
            if item.owner_id == "dbfox.data" and item.provider_name in allowed
        } if {"dbfox.data", "dbfox.workspace"} <= owners else {}
        self.resolvers = {r.kind: r.resolver for r in harness.snapshot.resource_resolvers}

    def alive(self):
        return (not self.stopped.is_set() and not self.host.closed.is_set()
                and not self.host.control.is_cancel_requested())

    def resources(self):
        with self.harness.session_factory() as db:
            run = RunRepository(db).get(self.run_id)
            roots = [r for r in resource_refs_for_run(db, run) if r.kind == WORKSPACE]
            if len(roots) != 1:
                raise PermissionError()
            items = {d.id: d for d in self.harness.discover(db, self.run_id) if d.kind == DATABASE}
            return roots[0], items

    def check(self):
        if not self.alive():
            raise PermissionError()
        root, items = self.resources()
        if root != self.root or any(items.get(k) != v for k, v in self.selected.items()):
            raise PermissionError()
        self.resolvers[WORKSPACE](root)

    def open(self, event):
        if not {"query_data", "sql_validate", "sql_execute_readonly"} <= self.tools.keys():
            raise PermissionError()
        self.root, available = self.resources()
        directory = self.resolvers[WORKSPACE](self.root)
        if str(directory.root) != event["root"] or str(self.root.version) != event["generation"]:
            raise PermissionError()
        self.selected = {key: available[key] for key in event["sources"]}
        if not self.selected:
            raise PermissionError()
        labels = json.dumps([(d.name, d.id) for d in self.selected.values()], ensure_ascii=False)
        if not confirm(self.run_id, self.host, {
            "title": "Pi · 本机命令与只读数据交付",
            "message": f"{directory.root}\n本机用户权限。命令及其子进程可读取并保存这些来源的数据，"
                       f"文件在命令结束后保留。\n{labels}\n\n{event['command']}",
        }):
            return None
        self.check()
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Request)
        self.server.daemon_threads = True
        self.server.channel = self
        self.thread = Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()
        return {"DBFOX_DATA_CHANNEL": f"{self.server.server_address[1]}:{self.token}"}

    def close(self):
        self.stopped.set()
        self.token = secrets.token_hex(32)
        if self.server:
            if hasattr(self, "thread"):
                self.server.shutdown()
                self.thread.join()
            self.server.server_close()
            self.server = None

    def _source(self, key):
        matches = ([self.selected[key]] if key in self.selected else
                   [d for d in self.selected.values() if key == d.name])
        if not matches:
            raise ToolInputError("Source not granted to this command. Check data_sources and dbfox.sources(). "
                                 "A saved program may use an old ID. Use a unique granted name or the current ID.")
        if len(matches) > 1:
            raise ToolInputError("Several granted sources share this name. Use an exact ID from dbfox.sources().")
        return matches[0].to_scope_ref()

    def read(self, request, sink, invocation, cancelled):
        self.check()
        action = request["action"]
        if action == "sources":
            sink.write(json.dumps([dict(id=d.id, name=d.name, version=d.version)
                                   for d in self.selected.values()], ensure_ascii=False).encode())
            return

        def stopped():
            # Called from SQLite's VM progress callback. The monitor owns
            # database-backed run and resource checks, including during backpressure.
            return cancelled.is_set() or self.stopped.is_set() or self.host.closed.is_set()

        if action in ("inspect", "search", "discover", "list", "overview"):
            tool = self.tools["catalog_overview" if action == "overview" else "schema_" + action]
            if action == "discover":
                refs = tuple(self._source(key) for key in request["sources"])
                args = dict(database_ids=[r.id for r in refs], queries=request["terms"],
                            distinct_tables=request.get("distinct_tables", False))
            else:
                refs = (self._source(request["source"]),)
                args = dict(database_id=refs[0].id)
                if action == "search":
                    args.update(queries=[request["term"]], distinct_tables=request.get("distinct_tables", False))
                elif action == "inspect":
                    args.update(targets=[request["term"]], column_terms=request.get("column_terms"),
                                note_id=request.get("note_id"), notes_before=request.get("notes_before"),
                                knowledge_term=request.get("knowledge_term"))
                elif action == "list":
                    args.update(name_filter=request.get("name_filter"))
                if request.get("cursor") is not None:
                    args["cursor"] = request["cursor"]
            inputs = tool.input_model(**args)
            ctx = ToolRunContext(invocation_id=invocation, idempotency_key=invocation,
                                 scope_refs=refs, resolved_resources={
                                     r.canonical(): self.resolvers[DATABASE](r) for r in refs},
                                 cancellation_probe=stopped)
            result = tool.run(inputs, ctx)
            self.check()
            sink.write(result.model_dump_json().encode())
            return
        if action != "query" or request["format"] not in ("arrow", "parquet"):
            raise ToolInputError("Expected an Arrow or Parquet query.")
        ref = self._source(request["source"])
        handle = self.resolvers[DATABASE](ref)

        def approve(sql):
            accepted = confirm(self.run_id, self.host, {
                "title": "Pi · 确认程序只读查询", "message": f"{ref.id}\n\n{sql}",
            }, cancelled=stopped)
            self.check()
            return accepted

        def checkpoint():
            if stopped():
                raise PermissionError()

        self.tools["query_data"].stream(
            ref, handle, request["sql"], invocation, stopped, approve,
            lambda cursor, metadata: encode(cursor, handle.dialect, sink, request["format"], checkpoint, metadata),
            parameters=request.get("parameters"),
        )
        self.check()
        checkpoint()
        self.completed_sql.add(sha256(request["sql"].encode("utf-8")).hexdigest())
