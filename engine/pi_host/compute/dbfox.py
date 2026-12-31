"""Client for the current confirmed DBFox command. Uses only stdlib until Arrow is requested."""
import argparse
from contextlib import contextmanager, ExitStack, nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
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


def _query(source, sql, format, parameters):
    # Withhold the IPC end marker / Parquet footer until the server confirms
    # successful transaction cleanup and a final authority check.
    tail = b""
    for block in _chunks("query", source=source, sql=sql, format=format, parameters=parameters):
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
def query_arrow(source, sql, *, parameters=None):
    """Use as a context manager. Iteration streams batches, read_all() materializes locally."""
    import pyarrow.ipc as ipc
    raw = _Reader(_query(source, sql, "arrow", parameters))
    try:
        with ipc.open_stream(raw) as reader:
            yield reader
    finally:
        raw.close()


def _preview(source, statement, parameters):
    """Consume the actual program to completion before publishing any rows."""
    rows = []
    total = 0
    remaining = 12000
    with query_arrow(source, statement, parameters=parameters) as reader:
        columns = reader.schema.names
        for batch in reader:
            total += batch.num_rows
            for index in range(min(batch.num_rows, 25 - len(rows))):
                if not remaining:
                    break
                values = [col[index].as_py() for col in batch.columns]
                line = json.dumps(values, ensure_ascii=False, default=str, allow_nan=False)
                size = len(line.encode("utf8"))
                if size > remaining:
                    remaining = 0
                    break
                remaining -= size
                rows.append(values)
    return dict(columns=columns, rows=rows, row_count=total, truncated=len(rows) < total)


@contextmanager
def _output_file(path, replace):
    if os.path.lexists(path) and not replace:
        raise FileExistsError("Output already exists.")
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            yield tmp
        if replace:
            os.replace(tmp.name, path)
        else:
            os.link(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def query_file(source, sql, output, *, replace=False, parameters=None):
    path = Path(output)
    format = {".parquet": "parquet", ".arrow": "arrow"}.get(path.suffix.lower())
    if format is None:
        raise ValueError("Use .parquet or .arrow (IPC stream).")
    with _output_file(path, replace) as tmp:
        for block in _query(source, sql, format, parameters):
            tmp.write(block)


def _local_file(root, name):
    """A receipt is untrusted data. Never interpret one of its paths as a command or URL."""
    relative = Path(name)
    if (relative.anchor or not relative.parts or ".." in relative.parts or ":" in str(name)
            or not str(name).isprintable()):
        raise ValueError("Use files relative to the current project directory.")
    path = root
    for part in relative.parts:
        path /= part
        if (part.endswith((" ", ".")) or path.is_symlink() or path.is_junction()
                or (os.name == "nt" and path.is_reserved())):
            raise ValueError("Use ordinary project files only.")
    if os.path.lexists(path):
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Use ordinary project files only.")
    return path


def _fingerprint(root, name):
    path = _local_file(root, name)
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        value = hashlib.file_digest(stream, "sha256").hexdigest()
        after = _local_file(root, name).stat()
        if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
                or before.st_size != after.st_size):
            raise RuntimeError(f"File changed while reading: {name}")
    return value


def _files(root, receipt, inputs, outputs):
    seen = {receipt}
    result = {}
    for role, names in (("inputs", inputs), ("outputs", outputs)):
        if isinstance(names, (str, os.PathLike)):
            raise ValueError(f"Pass a list of {role}.")
        result[role] = []
        for name in names:
            path = _local_file(root, name)
            if path in seen:
                raise ValueError("Keep inputs, outputs and receipt separate.")
            seen.add(path)
            result[role].append(path.relative_to(root).as_posix())
        if not result[role]:
            raise ValueError(f"Declare at least one file in {role}.")
    return result


@contextmanager
def track(receipt, *, inputs, outputs, replace=False):
    """Record declared local file versions around a successful calculation.

    Paths are relative to the working directory. Declare scripts, policies and
    frozen extracts too. Does not verify live databases, correctness or authorship.
    """
    root = Path.cwd()
    target = _local_file(root, receipt)
    files = _files(root, target, inputs, outputs)
    before = {name: _fingerprint(root, name) for name in files["inputs"]}
    with _output_file(target, replace) as tmp:
        yield
        products = {name: _fingerprint(root, name) for name in files["outputs"]}
        for name, digest in before.items():
            if _fingerprint(root, name) != digest:
                raise RuntimeError(f"Input changed during calculation: {name}")
        _local_file(root, receipt)
        record = dict(format="dbfox.files.v1", recorded_at=datetime.now(timezone.utc).isoformat(),
                      inputs=before, outputs=products)
        tmp.write(json.dumps(record, ensure_ascii=False, indent=2).encode())


def check(receipt):
    """Compare declared files only, without executing code or querying data sources."""
    root = Path.cwd()
    target = _local_file(root, receipt)
    record = json.loads(target.read_text(encoding="utf-8-sig"))
    if (not isinstance(record, dict) or record.get("format") != "dbfox.files.v1"
            or any(not isinstance(record.get(role), dict) for role in ("inputs", "outputs"))):
        raise ValueError("Expected a dbfox.track file receipt.")
    files = _files(root, target, record["inputs"], record["outputs"])
    changes = []
    checked = 0
    for role, names in files.items():
        for name in names:
            expected = record[role].get(name)
            if not isinstance(expected, str) or len(expected) != 64:
                raise ValueError("Invalid file version.")
            try:
                if _fingerprint(root, name) == expected:
                    checked += 1
                    continue
                status = "changed"
            except FileNotFoundError:
                status = "missing"
            changes.append(dict(role=role, path=name, status=status))
    return dict(files_match=not changes, matching_files=checked, changes=changes,
                live_data_checked=False, recorded_at=record.get("recorded_at"))


def reconcile(left, right, *, keys, amount=None, examples=0, exceptions=None, replace=False):
    """Compare two independent inputs at a common grain without materializing their join.

    Pass Arrow tables/readers or Parquet and IPC paths. Align column names and units
    first. Null keys never match. Amounts must be exact integers or decimals.
    Set exceptions to a Parquet path to retain every exceptional group for follow-up.
    """
    import duckdb
    import pyarrow as pa
    import pyarrow.parquet as pq

    if isinstance(keys, str) or not keys or len(set(keys)) != len(keys) or amount in keys:
        raise ValueError("Choose distinct key columns and a separate optional amount.")
    if not isinstance(examples, int) or examples < 0:
        raise ValueError("examples must be a nonnegative integer")
    if replace and exceptions is None:
        raise ValueError("Choose an exceptions file to replace.")
    if exceptions is not None:
        output = Path(exceptions)
        if output.suffix.lower() != ".parquet":
            raise ValueError("Use .parquet for exception groups.")
        if any(isinstance(s, (str, os.PathLike)) and Path(s).resolve() == output.resolve() for s in (left, right)):
            raise ValueError("Keep the exceptions file separate from the inputs.")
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
        mismatch = "a.unknowns=0 AND b.unknowns=0 AND a.total<>b.total"
        exceptional = f"a.n IS NULL OR b.n IS NULL OR a.n>1 OR b.n>1 OR a.unknowns+b.unknowns>0 OR ({mismatch})"
        result = db.execute(f"""SELECT
            coalesce(sum(a.n),0) left_rows, coalesce(sum(b.n),0) right_rows,
            count(*) FILTER (a.n>1) left_duplicate_groups, count(*) FILTER (b.n>1) right_duplicate_groups,
            coalesce(sum(a.n) FILTER ({missing}),0) left_null_key_rows,
            coalesce(sum(b.n) FILTER ({missing}),0) right_null_key_rows,
            coalesce(sum(a.n) FILTER (b.n IS NULL),0) left_unmatched_rows,
            coalesce(sum(b.n) FILTER (a.n IS NULL),0) right_unmatched_rows,
            count(*) FILTER (a.n>1 AND b.n>1) many_to_many_groups,
            count(*) FILTER ({exceptional}) exception_groups,
            coalesce(sum(a.n::HUGEINT*b.n),0) inner_join_rows,
            sum(a.total) left_total, sum(b.total) right_total,
            coalesce(sum(a.unknowns),0) left_missing_amounts, coalesce(sum(b.unknowns),0) right_missing_amounts,
            count(*) FILTER ({mismatch}) unequal_matched_totals {joined}""")
        report = dict(zip([col[0] for col in result.description], result.fetchone()))
        if amount is None:
            for key in ("left_total", "right_total", "left_missing_amounts", "right_missing_amounts", "unequal_matched_totals"):
                del report[key]
        if examples:
            rows = db.execute(f"""SELECT {by}, a.n, b.n, a.total, b.total, a.unknowns, b.unknowns {joined}
                WHERE {exceptional}
                ORDER BY ({mismatch}) DESC NULLS LAST, (a.n IS NULL OR b.n IS NULL) DESC, {by} LIMIT ?""", [examples])
            report["examples"] = [dict(key=dict(zip(keys, row)), rows=list(row[-6:-4]),
                                       **({"totals": list(row[-4:-2]), "missing": list(row[-2:])}
                                          if amount is not None else {}))
                                  for row in rows.fetchall()]
        if exceptions is not None:
            details = "coalesce(a.n,0) left_rows, coalesce(b.n,0) right_rows"
            if amount is not None:
                details += """, a.total left_total, b.total right_total,
                    a.unknowns left_missing_amounts, b.unknowns right_missing_amounts"""
            reader = db.execute(f"SELECT {by}, {details} {joined} WHERE {exceptional}").to_arrow_reader()
            names = [*keys, *reader.schema.names[len(keys):]]
            if len({name.casefold() for name in names}) != len(names):
                raise ValueError("Rename key columns that conflict with exception fields.")
            schema = pa.schema([field.with_name(name) for name, field in zip(names, reader.schema)])
            with _output_file(output, replace) as tmp, pq.ParquetWriter(tmp, schema) as writer:
                for batch in reader:
                    writer.write_batch(batch.rename_columns(names))
        return report


def main():
    parser = argparse.ArgumentParser(prog="dbfox")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("sources")
    cmd = commands.add_parser("check", help="Compare local file versions from dbfox.track (no live queries)",
                              description='Run from the same project directory as the calculation. '
                              'Python: with dbfox.track("close.dbfox.json", inputs=["orders.csv", "run.py"], '
                              'outputs=["report.md"], replace=True): ...')
    cmd.add_argument("receipt")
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
    cmd.add_argument("--exceptions", help="Write all unmatched, repeated, incomplete or unequal groups to Parquet")
    cmd.add_argument("--replace", action="store_true", help="Refresh the exception file atomically")
    cmd = commands.add_parser("query")
    cmd.add_argument("source")
    sql = cmd.add_mutually_exclusive_group(required=True)
    sql.add_argument("--sql")
    sql.add_argument("--sql-file", help="UTF-8 path, or - for stdin")
    cmd.add_argument("--params-file", help="JSON object of scalar values bound to :name placeholders")
    cmd.add_argument("--receipt", help="Record local SQL, parameter file and output versions using dbfox.track")
    target = cmd.add_mutually_exclusive_group(required=True)
    target.add_argument("--format", choices=["arrow", "parquet", "preview"],
                        help="Binary stdout or preview the first rows and total count as JSON")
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
        handlers = dict(sources=sources, overview=overview, tables=tables, search=search, reconcile=reconcile, check=check,
                        discover=discover, inspect=inspect)
        if args.action == "search" and args.source is None:
            if args.cursor:
                parser.error("Specify the source for this cursor.")
            result = search_sources(args.term, distinct_tables=args.distinct_tables)
        else:
            result = handlers[args.action](**{k: v for k, v in vars(args).items() if k != "action"})
        sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, default=str).encode() + b"\n")
        if args.action == "check" and not result["files_match"]:
            sys.exit(1)
        return
    receipt = nullcontext()
    if args.receipt:
        if not args.sql_file or args.sql_file == "-" or not args.output:
            parser.error("--receipt requires --sql-file and --output with relative project paths")
        inputs = [args.sql_file] + ([args.params_file] if args.params_file else [])
        receipt = track(args.receipt, inputs=inputs, outputs=[args.output], replace=args.replace)
    with receipt:
        statement = args.sql if args.sql is not None else (
            sys.stdin.buffer.read().decode("utf-8-sig") if args.sql_file == "-"
            else Path(args.sql_file).read_bytes().decode("utf-8-sig"))
        values = None
        if args.params_file:
            values = json.loads(Path(args.params_file).read_text(encoding="utf-8-sig"))
            if not isinstance(values, dict):
                parser.error("--params-file requires a JSON object")
        if args.output:
            query_file(args.source, statement, args.output, replace=args.replace, parameters=values)
        else:
            if args.replace:
                parser.error("--replace requires --output")
            if args.format == "preview":
                result = _preview(args.source, statement, values)
                sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, default=str).encode() + b"\n")
                return
            if sys.stdout.isatty():
                parser.error("Pipe binary output to a program or use --output.")
            for block in _query(args.source, statement, args.format, values):
                sys.stdout.buffer.write(block)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
