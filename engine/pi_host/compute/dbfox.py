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


def search(source, term):
    return json.loads(b"".join(_chunks("search", source=source, term=term)))


def inspect(source, table):
    return json.loads(b"".join(_chunks("inspect", source=source, term=table)))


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
    for name in ("search", "inspect"):
        cmd = commands.add_parser(name)
        cmd.add_argument("source")
        cmd.add_argument("term")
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
        result = sources() if args.action == "sources" else (
            search(args.source, args.term) if args.action == "search" else inspect(args.source, args.term))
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
