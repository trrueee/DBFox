"""Client for the current confirmed DBFox command. Uses only stdlib until Arrow is requested."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise RuntimeError("DBFox disconnected before confirming completion.")
    return data


def _chunks(action, **args):
    channel = os.environ.get("DBFOX_DATA_CHANNEL")
    if not channel:
        raise RuntimeError("Select data_sources on the Pi shell command to allow data access.")
    port, token = channel.split(":")
    payload = json.dumps(dict(action=action, token=token, **args)).encode() + b"\n"
    with socket.create_connection(("127.0.0.1", int(port))) as sock, sock.makefile("rb") as stream:
        sock.sendall(payload)
        while True:
            size, = struct.unpack("!I", _read(stream, 4))
            if not size:
                return
            if size == 0xffffffff:
                raise RuntimeError(stream.read(2048).decode("utf8", "replace"))
            if size > 65536:
                raise RuntimeError("Invalid response frame.")
            yield _read(stream, size)


def sources():
    return json.loads(b"".join(_chunks("sources")))


def overview(source):
    return json.loads(b"".join(_chunks("overview", source=source)))


def tables(source, *, name_filter=None, cursor=None):
    return json.loads(b"".join(_chunks("list", source=source, name_filter=name_filter, cursor=cursor)))


def search(source, term, *, cursor=None, distinct_tables=False):
    return json.loads(b"".join(_chunks("search", source=source, term=term,
                                       cursor=cursor, distinct_tables=distinct_tables)))


def search_sources(term, *, distinct_tables=False):
    """First page by source, restricted to this shell command's grants."""
    results = []
    for source in sources():
        page = search(source["id"], term, distinct_tables=distinct_tables)
        results.append({**source, "catalog_revision": page["catalog_revision"],
                        "needs_refresh": not page["catalog_revision"],
                        "candidates": page["candidates"], "continuations": page["continuations"]})
    return results


def iter_search(source, term, *, distinct_tables=False):
    """Yield ranked hits lazily. Changes to the catalog invalidate the traversal."""
    cursor = None
    while True:
        page = search(source, term, cursor=cursor, distinct_tables=distinct_tables)
        yield from page["candidates"]
        if not page["continuations"]:
            return
        cursor = page["continuations"][0]["cursor"]


def discover(sources, terms, *, distinct_tables=False):
    return json.loads(b"".join(_chunks("discover", sources=sources, terms=terms,
                                       distinct_tables=distinct_tables)))


def inspect(source, table, *, column_terms=None, cursor=None, knowledge_term=None,
            note_id=None, notes_before=None):
    return json.loads(b"".join(_chunks("inspect", source=source, term=table,
                                       note_id=note_id, notes_before=notes_before,
                                       column_terms=column_terms, cursor=cursor, knowledge_term=knowledge_term)))


def _query(source, sql, format):
    # Withhold the IPC end marker / Parquet footer until the server confirms
    # successful transaction cleanup and a final authority check.
    tail = b""
    for block in _chunks("query", source=source, sql=sql, format=format):
        data = tail + block
        if len(data) > 8:
            yield data[:-8]
        tail = data[-8:]
    if len(tail) != 8:
        raise RuntimeError("Missing data stream footer.")
    yield tail


class _Reader:
    closed = False

    def __init__(self, blocks):
        self.blocks = blocks
        self.pending = bytearray()

    def readable(self):
        return True

    def read(self, size):
        while len(self.pending) < size:
            block = next(self.blocks, None)
            if block is None:
                break
            self.pending.extend(block)
        data = bytes(self.pending[:size])
        del self.pending[:size]
        return data

    def close(self):
        self.blocks.close()
        self.closed = True


@contextmanager
def query_arrow(source, sql):
    """Use as a context manager. Iteration streams batches, read_all() materializes locally."""
    import pyarrow.ipc as ipc
    raw = _Reader(_query(source, sql, "arrow"))
    try:
        with ipc.open_stream(raw) as reader:
            yield reader
    finally:
        raw.close()


def query_file(source, sql, output):
    path = Path(output)
    format = {".parquet": "parquet", ".arrow": "arrow"}.get(path.suffix.lower())
    if format is None:
        raise ValueError("Use .parquet or .arrow (IPC stream).")
    if os.path.lexists(path):
        raise FileExistsError("Output already exists.")
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            for block in _query(source, sql, format):
                tmp.write(block)
        os.link(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(prog="dbfox")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("sources")
    commands.add_parser("setup", help="Install the separate locked Python environment with uv")
    commands.add_parser("overview").add_argument("source")
    cmd = commands.add_parser("tables")
    cmd.add_argument("source")
    cmd.add_argument("--name-filter")
    cmd.add_argument("--cursor", type=json.loads, help="next_cursor as JSON")
    cmd = commands.add_parser("search", help="Search one source or all sources granted to this command")
    cmd.add_argument("source", nargs="?")
    cmd.add_argument("term")
    cmd.add_argument("--cursor")
    cmd.add_argument("--distinct-tables", action="store_true")
    cmd = commands.add_parser("discover", help="Compare 2-8 selected sources and candidate links")
    cmd.add_argument("terms", nargs="+")
    cmd.add_argument("--source", dest="sources", action="append", required=True)
    cmd.add_argument("--distinct-tables", action="store_true")
    cmd = commands.add_parser("inspect")
    cmd.add_argument("source")
    cmd.add_argument("table")
    cmd.add_argument("--knowledge-term")
    notes = cmd.add_mutually_exclusive_group()
    notes.add_argument("--note-id", type=int, help="Expand an unverified agent_note search hit")
    notes.add_argument("--notes-before", type=int, help="Read older current notes using next_notes_before")
    cmd.add_argument("--cursor", type=json.loads, help="next_cursor as JSON")
    fields = cmd.add_mutually_exclusive_group()
    fields.add_argument("--column", dest="column_terms", action="append")
    fields.add_argument("--structure-only", dest="column_terms", action="store_const", const=[])
    cmd = commands.add_parser("query")
    cmd.add_argument("source")
    sql = cmd.add_mutually_exclusive_group(required=True)
    sql.add_argument("--sql")
    sql.add_argument("--sql-file", help="UTF-8 path, or - for stdin")
    target = cmd.add_mutually_exclusive_group(required=True)
    target.add_argument("--format", choices=["arrow", "parquet"], help="binary stdout")
    target.add_argument("--output", help="new .parquet or .arrow file")
    args = parser.parse_args()
    if args.action == "setup":
        env = os.environ.copy()
        env.pop("DBFOX_DATA_CHANNEL", None)
        env.pop("VIRTUAL_ENV", None)
        env["UV_PROJECT_ENVIRONMENT"] = env["DBFOX_COMPUTE"]
        sys.exit(subprocess.call(["uv", "sync", "--locked", "--inexact", "--no-config", "--project",
                                  str(Path(__file__).resolve().parent)], env=env))
    if args.action != "query":
        handlers = dict(sources=sources, overview=overview, tables=tables, search=search,
                        discover=discover, inspect=inspect)
        if args.action == "search" and args.source is None:
            if args.cursor:
                parser.error("Specify the source for this cursor.")
            result = search_sources(args.term, distinct_tables=args.distinct_tables)
        else:
            result = handlers[args.action](**{k: v for k, v in vars(args).items() if k != "action"})
        sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
        return
    statement = args.sql if args.sql is not None else (
        sys.stdin.buffer.read().decode("utf-8-sig") if args.sql_file == "-"
        else Path(args.sql_file).read_text(encoding="utf-8-sig"))
    if args.output:
        query_file(args.source, statement, args.output)
    else:
        if sys.stdout.isatty():
            parser.error("Pipe binary output to a program or use --output.")
        for block in _query(args.source, statement, args.format):
            sys.stdout.buffer.write(block)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
