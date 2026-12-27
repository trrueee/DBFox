"""Run queries against revision-bound Arrow datasets, expose versioned Parquet results."""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

import duckdb
import sqlglot
from sqlglot import exp

from catalog import get_source, require_current, source_add
from sources import columns, digest, fingerprint, quote, snapshot_path, source_path, write_relation


def result(db, id):
    entry = db.execute("SELECT body FROM results WHERE id=?", (id,)).fetchone()
    if not entry:
        raise ValueError("Unknown result id")
    meta = json.loads(entry[0])
    path = Path(".dbfox/data/results") / (meta["id"] + ".parquet")
    if digest(path) != meta["checksum"]:
        raise ValueError(f"Result {id} changed on disk. Re-run the original calculation.")
    return meta


def results(db, id=None, offset=0, limit=None):
    if id is not None:
        if offset or limit is not None:
            raise ValueError("Choose a result id or a history page")
        return [result(db, id)]
    if type(offset) is not int or offset < 0 or (limit is not None and (type(limit) is not int or not 1 <= limit <= 100)):
        raise ValueError("Use a non-negative result offset and a page size of 1–100")
    rows = db.execute("SELECT body FROM results ORDER BY rowid DESC LIMIT ? OFFSET ?",
                      (-1 if limit is None else limit, offset))
    return [json.loads(body) for body, in rows]


def cell(value):
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, int):
        return value if abs(value) < 2**53 else str(value)
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def page(meta, offset=0, limit=100):
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("Use a non-negative row offset and a page size of 1–10000")
    with duckdb.connect() as con:
        rows = con.read_parquet(meta["path"]).limit(limit, offset=offset).fetchall()
    return {key: meta[key] for key in ("id", "columns", "total")} | {
        "rows": [[cell(v) for v in r] for r in rows], "offset": offset
    }


def result_page(db, id, offset=0, limit=100):
    return page(result(db, id), offset, limit)


def column_profile(db, source_id, table, column, limit=5):
    """Fixed aggregate over a selected catalog column. No model SQL is accepted."""
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("Expected a limit between 1 and 20")
    source = get_source(db, source_id)
    require_current(source)
    for i, meta in enumerate(source["tables"]):
        if meta["table"] != table:
            continue
        field = next((c for c in meta["columns"] if c["name"] == column), None)
        if not field:
            raise ValueError("Unknown column")
        with duckdb.connect() as con:
            values = con.read_parquet(str(snapshot_path(source, i))).project(quote(column) + " AS x")
            total, missing, distinct, low, high = values.aggregate(
                "count(*), count(*) - count(x), approx_count_distinct(x), min(x), max(x)"
            ).fetchone()
            top = values.filter("x IS NOT NULL").aggregate("x, count(*) AS n", "x").order(
                "n DESC, x ASC").limit(limit).fetchall()
        return dict(source_id=source_id, revision=source["revision"], table=table, column=column,
                    type=field["type"], total=total, nulls=missing, approx_distinct=distinct,
                    min=cell(low), max=cell(high), top=[dict(value=cell(x), count=n) for x, n in top])
    raise ValueError("Unknown table")


@contextmanager
def query(db, sql):
    import pyarrow.dataset as ds

    # No file system or implicit Python replacement scans in the SQL connection.
    with duckdb.connect(config={"enable_external_access": False, "python_enable_replacements": False,
                                "autoinstall_known_extensions": False, "autoload_known_extensions": False}) as con:
        statements = con.extract_statements(sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise ValueError("Expected one read-only SELECT statement")
        parsed = sqlglot.parse(sql, read="duckdb")
        if len(parsed) != 1 or not isinstance(parsed[0], exp.Query):
            raise ValueError("Expected one read-only SELECT statement")
        tree = parsed[0]
        if tree.find(exp.Into, exp.Lock, exp.DML, exp.DDL):
            raise ValueError("Only read-only SELECT statements are supported")
        aliases = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
        revisions = {}
        refs = {}
        registered = set()
        for ref in tree.find_all(exp.Table):
            if isinstance(ref.this, exp.GenerateSeries):
                continue
            if not isinstance(ref.this, exp.Identifier) or ref.catalog:
                raise ValueError("Use catalog tables, prior results or range() in FROM")
            sid, name = ref.db.lower(), ref.name.lower()
            if (sid, name) in registered:
                continue
            if sid:
                if sid not in revisions:
                    src = get_source(db, sid)
                    require_current(src)
                    revisions[sid] = src
                    con.execute("CREATE SCHEMA " + quote(sid))
                source = revisions[sid]
                for i, table in enumerate(source["tables"]):
                    if table["table"].lower() == name:
                        path = snapshot_path(source, i)
                        internal = "arrow_" + uuid.uuid4().hex
                        con.register(internal, ds.dataset(str(path), format="parquet"))
                        con.execute(f"CREATE VIEW {quote(sid)}.{quote(table['table'])} AS SELECT * FROM {internal}")
                        break
                else:
                    raise ValueError(f"Unknown table {sid}.{name}")
            elif name in aliases:
                continue
            elif name.startswith("result_"):
                meta = result(db, name)
                refs[name] = meta["checksum"]
                con.register(name, ds.dataset(meta["path"], format="parquet"))
            else:
                raise ValueError(f"Qualify {name} with its source id, e.g. sales.data")
            registered.add((sid, name))
        con.execute("SET lock_configuration=true")
        relation = con.sql(sql)
        yield relation, {
            "sql": sql, "columns": columns(relation), "inputs": list(refs), "input_hashes": refs,
            "sources": sorted(revisions),
            "revisions": {sid: src["revision"] for sid, src in revisions.items()},
            "locations": {sid: src["path"] for sid, src in revisions.items()},
            "tables": sorted(sid + "." + name for sid, name in registered if sid)
        }


def validation_id(plan):
    return "validation_" + hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def sql_validate(db, sql):
    with query(db, sql) as (_, plan):
        artifact = validation_id(plan)
        with db:
            db.execute("INSERT OR IGNORE INTO validations VALUES (?,?)", (artifact, json.dumps(plan)))
        return {"validation_artifact_id": artifact, **plan}


def publish(db, path, kind, code, inputs, sources, **evidence):
    with duckdb.connect() as con:
        relation = con.read_parquet(str(path))
        total = relation.aggregate("count(*)").fetchone()[0]
        meta = dict(id=path.stem, path=path.as_posix(), checksum=digest(path),
                    columns=columns(relation), total=total, kind=kind, code=code, inputs=inputs,
                    created_at=dt.datetime.now(dt.timezone.utc).isoformat(), sources=sources, **evidence)
    preview = page(meta)
    with db:
        db.execute("BEGIN IMMEDIATE")
        for sid, revision in evidence.get("revisions", {}).items():
            if get_source(db, sid)["revision"] != revision:
                raise ValueError(f"Source {sid} changed during execution")
        db.execute("INSERT INTO results VALUES (?,?)", (meta["id"], json.dumps(meta)))
    return preview


@contextmanager
def output_path():
    path = Path(".dbfox/data/results") / ("result_" + uuid.uuid4().hex + ".parquet")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def sql_execute_readonly(db, validation_artifact_id):
    return execute_validated(db, validation_artifact_id)


def execute_validated(db, validation_artifact_id, **lineage):
    row = db.execute("SELECT body FROM validations WHERE id=?", (validation_artifact_id,)).fetchone()
    if not row or validation_id(plan := json.loads(row[0])) != validation_artifact_id:
        raise ValueError("Missing or invalid SQL validation artifact")
    with output_path() as dest:
        with query(db, plan["sql"]) as (relation, current):
            if current != plan:
                raise ValueError("Inputs changed. Validate this SQL again.")
            write_relation(relation, dest)
        return publish(db, dest, "sql", plan["sql"], plan["inputs"], plan["sources"],
                       validation_artifact_id=validation_artifact_id,
                       revisions=plan["revisions"], tables=plan["tables"], locations=plan["locations"],
                       **lineage)


def rebind(sql, updated):
    """Replace only table references. Keep old qualifiers, literals and comments intact."""
    edits = []
    for ref in sqlglot.parse_one(sql, read="duckdb").find_all(exp.Table):
        old = ref.name.lower()
        if ref.db or old not in updated or updated[old] == old:
            continue
        start, stop = ref.this.meta["start"], ref.this.meta["end"] + 1
        name = updated[old]
        if not ref.alias:
            name += " AS " + sql[start:stop]
        edits.append((start, stop, name))
    for start, stop, name in sorted(edits, reverse=True):
        sql = sql[:start] + name + sql[stop:]
    return sql


def result_refresh(db, id):
    """Explicit workbench action. Each SQL node gets a new validation and version."""
    graph = {}
    locations = {}

    def visit(node):
        if node in graph:
            return
        item = result(db, node)
        if item["kind"] == "sql":
            for parent in item["inputs"]:
                visit(parent)
            for sid in item["sources"]:
                file = item["locations"][sid]
                if get_source(db, sid)["path"] != file:
                    raise ValueError(f"Source {sid} now points to a different file")
                locations[sid] = file
        graph[node] = item

    visit(id)
    if graph[id]["kind"] != "sql":
        raise ValueError("Open Python code in the editor, review it and run it explicitly.")
    for sid, file in locations.items():
        if fingerprint(source_path(file)) != get_source(db, sid)["fingerprint"]:
            source_add(db, file, sid)
    revisions = {sid: get_source(db, sid)["revision"] for sid in locations}
    updated = {}
    fixed = []
    for node, item in graph.items():
        if item["kind"] == "python":
            updated[node] = node
            fixed.append(node)
            continue
        sql = rebind(item["code"], {key: updated[key] for key in item["inputs"]})
        plan = sql_validate(db, sql)
        if any(revisions[sid] != rev for sid, rev in plan["revisions"].items()):
            raise ValueError("Source changed during refresh")
        output = execute_validated(db, plan["validation_artifact_id"], refreshed_from=node)
        updated[node] = output["id"]
    return output | {"fixed_inputs": fixed, "refreshed": updated}


def python_run(db, code, inputs=None):
    """Open-ended local execution. Requires the same trust as Pi shell access."""
    paths = {name: result(db, name)["path"] for name in (inputs or [])}
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "PATH", "USERPROFILE", "HOME", "WINDIR", "COMSPEC", "TEMP", "TMP", "LANG", "LC_ALL"
    }}
    with output_path() as dest, tempfile.TemporaryFile() as out:
        child = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(__file__).with_name("python_cell.py"))],
            input=json.dumps({"code": code, "frames": paths, "dest": dest.as_posix()}).encode(),
            stdout=out, stderr=subprocess.STDOUT, env=env, timeout=300, check=False,
        )
        out.seek(max(0, out.tell() - 8192))
        text = out.read().decode("utf-8", errors="replace")
        if child.returncode:
            raise ValueError(text[-2048:] or "Python exited without a result")
        if not dest.is_file():
            with duckdb.connect() as con:
                write_relation(con.sql("SELECT ?::VARCHAR AS stdout", params=[text]), dest)
        return publish(db, dest, "python", code, list(paths), []) | {"stdout": text}
