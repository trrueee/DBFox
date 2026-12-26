"""Client for the current confirmed DBFox command. Uses only stdlib until Arrow is requested."""
import argparse
from contextlib import contextmanager, ExitStack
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


def query_file(source, sql, output, *, replace=False):
    path = Path(output)
    format = {".parquet": "parquet", ".arrow": "arrow"}.get(path.suffix.lower())
    if format is None:
        raise ValueError("Use .parquet or .arrow (IPC stream).")
    if os.path.lexists(path) and not replace:
        raise FileExistsError("Output already exists.")
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            for block in _query(source, sql, format):
                tmp.write(block)
        if replace:
            os.replace(tmp.name, path)
        else:
            os.link(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def reconcile(left, right, *, keys, amount=None, examples=0):
    """Compare two independent inputs at a common grain without materializing their join.

    Pass Arrow tables/readers or Parquet and IPC paths. Align column names and units
    first. Null keys never match. Amounts must be exact integers or decimals.
    """
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq

    if isinstance(keys, str) or not keys or len(set(keys)) != len(keys) or amount in keys:
        raise ValueError("Choose distinct key columns and a separate optional amount.")
    if not isinstance(examples, int) or examples < 0:
        raise ValueError("examples must be a nonnegative integer")
    columns = [*keys, *([amount] if amount is not None else [])]
    aliases = [f"k{i}" for i in range(len(keys))]
    by = ", ".join(aliases)
    missing = " OR ".join(f"{k} IS NULL" for k in aliases)
    with ExitStack() as stack:
        db = stack.enter_context(duckdb.connect(config={"enable_external_access": "false"}))
        types = None
        for side, source in (("lhs", left), ("rhs", right)):
            if isinstance(source, (str, os.PathLike)):
                path = Path(source)
                file = stack.enter_context(path.open("rb"))
                if path.suffix.lower() == ".parquet":
                    parquet = pq.ParquetFile(file)
                    schema = pa.schema([field for field in parquet.schema_arrow if field.name in columns])
                    source = pa.RecordBatchReader.from_batches(schema, parquet.iter_batches(columns=schema.names))
                else:
                    magic = file.read(6)
                    file.seek(0)
                    if magic == b"ARROW1":
                        reader = pa.ipc.open_file(file)
                        source = pa.RecordBatchReader.from_batches(
                            reader.schema, (reader.get_batch(i) for i in range(reader.num_record_batches)))
                    else:
                        source = pa.ipc.open_stream(file)
            if len(set(n.casefold() for n in source.schema.names)) != len(source.schema.names):
                raise ValueError("Ambiguous column names")
            if not set(columns).issubset(source.schema.names):
                raise ValueError(f"Check {side} columns: {columns}")
            current = [source.schema.field(k).type for k in columns]
            if types is not None and types != current:
                raise ValueError(f"Align key and amount types explicitly: {types} vs {current}")
            types = current
            if amount is not None and not (pa.types.is_integer(types[-1]) or pa.types.is_decimal128(types[-1])):
                raise ValueError("Use integer minor units or Decimal128 for exact reconciliation.")
            # Fixed SQL names only. DuckDB projects columns and groups each input once.
            db.register(side, source)
            projected = db.table(side).select(*[duckdb.ColumnExpression(k).alias(f"k{i}")
                                                 for i, k in enumerate(columns)])
            projected.create_view(side + "_values")
            value = f"k{len(keys)}" if amount is not None else "0"
            db.execute(f"""CREATE TEMP TABLE {side}_groups AS
                SELECT {by}, count(*) n, sum({value}) total, count(*)-count({value}) unknowns
                FROM {side}_values GROUP BY {by}""")
        joined = f"FROM lhs_groups a FULL OUTER JOIN rhs_groups b USING ({by})"
        mismatch = "a.n IS NOT NULL AND b.n IS NOT NULL AND a.total IS DISTINCT FROM b.total"
        result = db.execute(f"""SELECT
            coalesce(sum(a.n),0) left_rows, coalesce(sum(b.n),0) right_rows,
            count(*) FILTER (a.n>1) left_duplicate_groups, count(*) FILTER (b.n>1) right_duplicate_groups,
            coalesce(sum(a.n) FILTER ({missing}),0) left_null_key_rows,
            coalesce(sum(b.n) FILTER ({missing}),0) right_null_key_rows,
            coalesce(sum(a.n) FILTER (b.n IS NULL),0) left_unmatched_rows,
            coalesce(sum(b.n) FILTER (a.n IS NULL),0) right_unmatched_rows,
            count(*) FILTER (a.n>1 AND b.n>1) many_to_many_groups,
            coalesce(sum(a.n::HUGEINT*b.n),0) inner_join_rows,
            sum(a.total) left_total, sum(b.total) right_total,
            coalesce(sum(a.unknowns),0) left_missing_amounts, coalesce(sum(b.unknowns),0) right_missing_amounts,
            count(*) FILTER ({mismatch}) unequal_matched_totals {joined}""")
        report = dict(zip([col[0] for col in result.description], result.fetchone()))
        if amount is None:
            for key in ("left_total", "right_total", "left_missing_amounts", "right_missing_amounts", "unequal_matched_totals"):
                del report[key]
        if examples:
            rows = db.execute(f"""SELECT {by}, a.n, b.n, a.total, b.total {joined}
                WHERE a.n IS NULL OR b.n IS NULL OR a.n>1 OR b.n>1 OR a.unknowns+b.unknowns>0 OR ({mismatch})
                ORDER BY ({mismatch}) DESC, a.n IS NULL OR b.n IS NULL DESC, {by} LIMIT ?""", [examples])
            report["examples"] = [dict(key=dict(zip(keys, row)), rows=list(row[-4:-2]),
                                       **({"totals": list(row[-2:])} if amount is not None else {}))
                                  for row in rows.fetchall()]
        return report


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
    cmd = commands.add_parser("reconcile", help="Check join multiplicity and totals in local Parquet/Arrow inputs")
    cmd.add_argument("left")
    cmd.add_argument("right")
    cmd.add_argument("--key", dest="keys", action="append", required=True)
    cmd.add_argument("--amount", help="Exact amount column in the same unit on both sides")
    cmd.add_argument("--examples", type=int, default=0, help="Include this many exceptional keys (default none)")
    cmd = commands.add_parser("query")
    cmd.add_argument("source")
    sql = cmd.add_mutually_exclusive_group(required=True)
    sql.add_argument("--sql")
    sql.add_argument("--sql-file", help="UTF-8 path, or - for stdin")
    target = cmd.add_mutually_exclusive_group(required=True)
    target.add_argument("--format", choices=["arrow", "parquet"], help="binary stdout")
    target.add_argument("--output", help="new .parquet or .arrow file")
    cmd.add_argument("--replace", action="store_true", help="Atomically refresh an existing output after success")
    args = parser.parse_args()
    if args.action == "setup":
        env = os.environ.copy()
        env.pop("DBFOX_DATA_CHANNEL", None)
        env.pop("VIRTUAL_ENV", None)
        env["UV_PROJECT_ENVIRONMENT"] = env["DBFOX_COMPUTE"]
        sys.exit(subprocess.call(["uv", "sync", "--locked", "--inexact", "--no-config", "--project",
                                  str(Path(__file__).resolve().parent)], env=env))
    if args.action != "query":
        handlers = dict(sources=sources, overview=overview, tables=tables, search=search, reconcile=reconcile,
                        discover=discover, inspect=inspect)
        if args.action == "search" and args.source is None:
            if args.cursor:
                parser.error("Specify the source for this cursor.")
            result = search_sources(args.term, distinct_tables=args.distinct_tables)
        else:
            result = handlers[args.action](**{k: v for k, v in vars(args).items() if k != "action"})
        sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, default=str).encode() + b"\n")
        return
    statement = args.sql if args.sql is not None else (
        sys.stdin.buffer.read().decode("utf-8-sig") if args.sql_file == "-"
        else Path(args.sql_file).read_text(encoding="utf-8-sig"))
    if args.output:
        query_file(args.source, statement, args.output, replace=args.replace)
    else:
        if args.replace:
            parser.error("--replace requires --output")
        if sys.stdout.isatty():
            parser.error("Pipe binary output to a program or use --output.")
        for block in _query(args.source, statement, args.format):
            sys.stdout.buffer.write(block)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
