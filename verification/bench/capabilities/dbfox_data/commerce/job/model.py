"""Fixed, reviewed SELECT models over frozen source bytes, not an arbitrary SQL service."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path
import re
import sqlite3

import duckdb
import sqlglot
from sqlglot import exp

from engineering import local_job
from engineering.local_job import Build, Json, Rejected, digest
from . import reference


HERE = Path(__file__).resolve().parent
START, END = date(2026, 10, 1), date(2026, 10, 8)
DAYS = [(START + timedelta(days=i),) for i in range((END - START).days)]
MAX_ROWS = 20_000
CONFIG = {
    "enable_external_access": False, "autoinstall_known_extensions": False,
    "autoload_known_extensions": False, "allow_unsigned_extensions": False,
    "threads": 1, "memory_limit": "128MB", "max_temp_directory_size": "0B",
    "lock_configuration": True,
}
# Strict SQLite column order and declared types. The adapter maps only these four
# trusted ordinary tables to equivalent DuckDB types. No ATTACH or extension.
SOURCES = {
    "t_trade_01": ("orders", "trade_no", "trade_no buyer_ref ccy payment_state opened_utc paid_utc list_cent settled_cent"),
    "t_basket_12": ("orders", "detail_no", "detail_no trade_no sku_ref units subtotal_cent"),
    "t_reverse_03": ("orders", "reverse_no", "reverse_no trade_no decision returned_utc returned_cent"),
    "inv_07": ("stock", "item_code,site", "item_code site available_units"),
}
NUMERIC = {"detail_no", "units", "list_cent", "settled_cent", "returned_cent", "subtotal_cent", "available_units"}
OPTIONAL = {"paid_utc", "returned_utc"}
MODELS = {
    "int_paid": ("view", "trade_no", ["t_trade_01"]),
    "int_returns": ("view", "reverse_no", ["t_reverse_03", "int_paid"]),
    "int_cohort": ("view", "trade_no", ["int_paid", "period_days", "int_returns"]),
    "mart_day": ("table", "local_day", ["period_days", "int_cohort", "int_returns"]),
    "mart_stock": ("table", "sku", ["t_basket_12", "inv_07", "int_cohort"]),
}
MARTS = {
    "mart_day": ["local_day", "orders_paid", "paid_cent", "cohort_refund_cent",
                 "cohort_net_cent", "cash_refund_cent", "cash_net_cent"],
    "mart_stock": ["sku", "units", "paid_cent", "stock", "shortage"],
}
RULES = {
    "trade_unique", "line_unique", "refund_unique", "stock_unique", "trade_domain", "line_domain",
    "stock_domain", "line_order", "line_balance", "refund_domain", "refund_balance",
}


def _sql(name: str, deps: list[str]) -> str:
    sql = (HERE / "models" / (name + ".sql")).read_bytes().decode("utf-8")
    trees = sqlglot.parse(sql, read="duckdb")
    if (len(trees) != 1 or not isinstance(trees[0], (exp.Select, exp.Union))
            or {t.name for t in trees[0].find_all(exp.Table)} != set(deps)):
        raise Rejected("model_dependency." + name)
    return sql


def bundle() -> tuple[Json, Build]:
    """SQL and approval metadata use the same in-memory text, never a second read."""
    known = set(SOURCES) | {"period_days"}
    sql = {"source_quality": _sql("source_quality", list(SOURCES))}
    lineage = {}
    for name, (kind, key, deps) in MODELS.items():
        if not known.issuperset(deps):
            raise Rejected("dependency_order")
        sql[name] = _sql(name, deps)
        lineage[name] = {"storage": kind, "key": key, "inputs": deps}
        known.add(name)
    model = {
        "asset": "commerce_week", "version": "1.0.0", "mode": "bounded_full_rebuild",
        "start_inclusive": START.isoformat(), "end_exclusive": END.isoformat(), "offset": "+08:00",
        "currency": "CNY", "unit": "cent", "stock_basis": "fixed_available_snapshot_vs_period_units",
        "grain": {"mart_day": "one local calendar day", "mart_stock": "one sold textual SKU"},
        "lineage": lineage, "sources": {
            table: {"resource": resource, "key": key, "columns": names.split()}
            for table, (resource, key, names) in SOURCES.items()
        },
        "period_days": "daily spine from inclusive start through exclusive end minus one day",
        "sql_sha256": {name: sha256(content.encode()).hexdigest() for name, content in sql.items()},
        "code_sha256": {
            Path(file).name: sha256(Path(file).read_bytes()).hexdigest()
            for file in (__file__, reference.__file__, local_job.__file__)
        },
        "engine": {"duckdb": duckdb.__version__, "sqlite": sqlite3.sqlite_version,
                   "sqlglot": sqlglot.__version__, "duckdb_config": CONFIG},
        "max_rows_per_source_table": MAX_ROWS, "projection": "read-only SQLite export, not a managed Snapshot",
    }
    return model, partial(_build, sql=sql)


def _check_cell(column: str, value: object) -> None:
    if value is None and column in OPTIONAL:
        return
    if column in NUMERIC:
        if type(value) is not int or abs(value) > 10**12:
            raise Rejected("integer." + column)
        return
    if (type(value) is not str or not value.strip() or value.strip() != value
            or len(value) > 128 or "\x00" in value):
        raise Rejected("text." + column)
    if column.endswith("_utc"):
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value):
            raise Rejected("timestamp." + column)
        try:
            instant = datetime.fromisoformat(value)
            if not 1970 <= instant.year <= 2099:
                raise ValueError
        except ValueError:
            raise Rejected("timestamp." + column) from None


def _read(raw: dict[str, bytes]) -> dict[str, list[tuple]]:
    if set(raw) != {resource for resource, _, _ in SOURCES.values()}:
        raise Rejected("source_set")
    rows = {}
    for resource, blob in raw.items():
        try:
            with closing(sqlite3.connect(":memory:")) as source:
                source.deserialize(blob)
                source.execute("PRAGMA query_only=ON")
                source.execute("PRAGMA trusted_schema=OFF")
                tables = {
                    name: kind for _, name, kind, *_ in source.execute("PRAGMA main.table_list")
                    if not name.startswith("sqlite_")
                }
                if tables != {k: "table" for k, v in SOURCES.items() if v[0] == resource}:
                    raise Rejected("table_set." + resource)
                for name in tables:
                    names = SOURCES[name][2].split()
                    cols = [(col, typ.upper(), hidden) for _, col, typ, *_, hidden
                            in source.execute(f"PRAGMA main.table_xinfo({name})")]
                    if cols != [(col, "INTEGER" if col in NUMERIC else "TEXT", 0) for col in names]:
                        raise Rejected("columns." + name)
                    data = source.execute(f"SELECT * FROM main.{name} LIMIT ?", (MAX_ROWS + 1,)).fetchall()
                    if len(data) > MAX_ROWS:
                        raise Rejected("input_limit." + name)
                    for row in data:
                        for col, value in zip(names, row, strict=True):
                            _check_cell(col, value)
                    rows[name] = data
        except sqlite3.Error:
            raise Rejected("sqlite." + resource) from None
    return rows


def _project(folder: Path, results: dict[str, list[tuple]]) -> None:
    """An exact typed export for the existing SQLite profile. No source rows."""
    path = folder / "projection.sqlite"
    with closing(sqlite3.connect(path)) as db, db:
        for name, cols in MARTS.items():
            fields = [cols[0] + " TEXT NOT NULL PRIMARY KEY"]
            fields.extend(c + " INTEGER" + ("" if c in ("stock", "shortage") else " NOT NULL") for c in cols[1:])
            db.execute(f"CREATE TABLE {name} ({', '.join(fields)}) STRICT")
            db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in cols)})", results[name])
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for name in MARTS:
            if results[name] != db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall():
                raise Rejected("projection." + name)


def _build(folder: Path, inputs: dict[str, bytes], *, sql: dict[str, str]) -> Json:
    raw = _read(inputs)
    expected = {}
    results = {}
    assets = {}
    path = folder / "warehouse.duckdb"
    with duckdb.connect(str(path), config=CONFIG) as db:
        db.execute("BEGIN")
        db.execute("CREATE TABLE period_days (local_day DATE PRIMARY KEY)")
        db.executemany("INSERT INTO period_days VALUES (?)", DAYS)
        for name, rows in raw.items():
            cols = SOURCES[name][2].split()
            fields = [c + (" BIGINT" if c in NUMERIC else " VARCHAR") for c in cols]
            db.execute(f"CREATE TABLE {name} ({', '.join(fields)})")
            if rows:
                db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in cols)})", rows)
        counts = db.execute(sql["source_quality"]).fetchall()
        checks = dict(counts)
        if set(checks) != RULES or len(counts) != len(RULES) or any(checks.values()):
            raise Rejected("source_quality", checks)
        expected = reference.reference(raw, START, END)
        for name, (storage, key, _) in MODELS.items():
            db.execute(f"CREATE {storage} {name} AS " + sql[name])
            n, unique = db.execute(f"SELECT COUNT(*), COUNT(DISTINCT {key}) FROM {name}").fetchone()
            checks["key." + name] = n - unique
            assets[name] = {"rows": n, "key": key}
        for name, columns in MARTS.items():
            cursor = db.execute(f"SELECT * FROM {name} ORDER BY 1")
            output_fields = [(x[0], str(x[1])) for x in cursor.description]
            if output_fields != [(columns[0], "VARCHAR"), *((c, "BIGINT") for c in columns[1:])]:
                raise Rejected("output_schema." + name)
            rows = cursor.fetchall()
            checks["independent." + name] = int(rows != expected[name])
            assets[name].update(columns=columns, rows_sha256=digest(rows))
            results[name] = rows
        if any(checks.values()):
            raise Rejected("output_quality", checks)
        db.execute("COMMIT")
        db.execute("CHECKPOINT")

    # Re-open the sealed database instead of verifying only in-memory relations.
    with duckdb.connect(str(path), read_only=True, config=CONFIG) as check:
        for name in MARTS:
            checks["reopened." + name] = int(check.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall() != expected[name])
    _project(folder, results)
    checks["projection_roundtrip"] = 0
    return {
        "checks": checks, "input_rows": {k: len(v) for k, v in raw.items()},
        "assets": assets,
        "week": {k: sum(row[i] for row in results["mart_day"]) for i, k in enumerate(MARTS["mart_day"]) if i},
        "oracle": "independent Python arithmetic over the two frozen SQLite images",
    }
