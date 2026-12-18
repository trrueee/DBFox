"""Profile real sources via DuckDB without DBFox, prompts or inferred business rules.

Run from the repository root with python -m verification.testkit.data_discovery_baseline.
The four local Parquet inputs are derived by training/commerce_data.py (CC BY 4.0):
Chen, Online Retail, doi:10.24432/C5BW33, invoices renumbered and split from lines;
Sakar & Kastro, Online Shoppers Purchasing Intention, doi:10.24432/C5F88Q,
selected session attributes split from engagement with an independent row number.
No data is downloaded. The report contains aggregates and file digests only.
"""

from collections import Counter
from contextlib import closing
from datetime import date
from hashlib import file_digest
from itertools import combinations
import json
from pathlib import Path
import sqlite3

import duckdb

__all__ = ["build_source", "driver_profile"]
_ROOT = Path(__file__).resolve().parents[2] / ".dbfox" / "commerce"
_FILES = {name: _ROOT / domain / f"{name}.parquet"
          for domain, name in (("retail", "invoices"), ("retail", "line_items"),
                               ("visits", "sessions"), ("visits", "engagement"))}


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _load(db):
    for name, path in _FILES.items():
        db.read_parquet(str(path)).create_view(name)


def build_source(path: Path) -> None:
    """Build an unlabelled SQLite fixture. Callers supply a new temporary file."""
    path = Path(path)
    path.touch(exist_ok=False)
    try:
        with closing(sqlite3.connect(path)) as dest, duckdb.connect() as src:
            _load(src)
            dest.execute("PRAGMA temp_store=MEMORY")
            with dest:
                dest.execute("BEGIN")
                for table in _FILES:
                    reader = src.execute(f"SELECT * FROM {_quote(table)}")
                    schema = [(field[0], str(field[1])) for field in reader.description]
                    columns = ", ".join(f"{_quote(name)} {dtype}" for name, dtype in schema)
                    dest.execute(f"CREATE TABLE {_quote(table)} ({columns})")
                    sql = f"INSERT INTO {_quote(table)} VALUES ({','.join('?' for _ in schema)})"
                    while batch := reader.fetchmany(8192):
                        dest.executemany(sql, (tuple(v.isoformat() if isinstance(v, date) else v for v in row)
                                               for row in batch))
                    for key, _ in schema:
                        if key.endswith("_id"):
                            dest.execute(f"CREATE INDEX {_quote(table + '_' + key)} "
                                         f"ON {_quote(table)} ({_quote(key)})")
    except BaseException:
        path.unlink()
        raise


def driver_profile(path: Path, fields: tuple[str, str]):
    """Direct sqlite3 + Python reference for these non-null, integer-key fixtures."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        schema = {table: {col: dtype for _, col, dtype, *_ in db.execute(
            f"PRAGMA table_info({_quote(table)})")}
            for table, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        left, right = ([t for t in schema if field in schema[t]] for field in fields)
        (a,), (b,) = left, right
        key, = (name for name in schema[a].keys() & schema[b].keys()
                if schema[a][name] == schema[b][name])
        counts = [Counter(k for k, in db.execute(f"SELECT {_quote(key)} FROM {_quote(t)}"))
                  for t in (a, b)]
    l, r = counts
    assert None not in l and None not in r
    common = l.keys() & r.keys()
    joined = sum(l[k] * r[k] for k in common)
    return dict(tables=[a, b], left=[key], right=[key], leftRows=l.total(), rightRows=r.total(),
                leftKeys=len(l), rightKeys=len(r), joined=joined, maxRight=max(r.values()),
                factor=joined / sum(l[k] for k in common))


def _relation(db, left, right):
    # Count matches per key before joining, so a poor candidate cannot create
    # a Cartesian explosion. SQL NULLs never match.
    def counts(field):
        table, key = map(_quote, field)
        return f"SELECT {key} k, count(*) n FROM {table} WHERE {key} IS NOT NULL GROUP BY 1"

    row = db.execute(f"""
        WITH l AS ({counts(left)}), r AS ({counts(right)})
        SELECT count(l.n) AS left_keys, count(r.n) AS right_keys,
               count(*) FILTER (WHERE l.n IS NOT NULL AND r.n IS NOT NULL) AS common_keys,
               coalesce(sum(l.n * r.n), 0) AS inner_rows,
               coalesce(max(l.n) FILTER (WHERE r.n IS NOT NULL), 0) AS max_left_per_key,
               coalesce(max(r.n) FILTER (WHERE l.n IS NOT NULL), 0) AS max_right_per_key,
               count(*) FILTER (WHERE l.n IS NOT NULL AND r.n > 1) AS left_keys_with_fanout,
               count(*) FILTER (WHERE r.n IS NOT NULL AND l.n > 1) AS right_keys_with_fanout
        FROM l FULL OUTER JOIN r USING (k)
    """)
    metrics = dict(zip([f[0] for f in row.description], row.fetchone(), strict=True))
    return {"left": ".".join(left), "right": ".".join(right), **metrics}


def _report():
    tables, keys = {}, []
    with duckdb.connect() as db:
        _load(db)
        for table, path in _FILES.items():
            with path.open("rb") as source:
                digest = file_digest(source, "sha256").hexdigest()
            schema = db.execute(f"DESCRIBE {_quote(table)}").fetchall()
            profiles = {}
            for name, dtype, *_ in schema:
                col = _quote(name)
                n, distinct = db.execute(f"SELECT count({col}), count(DISTINCT {col}) "
                                         f"FROM {_quote(table)}").fetchone()
                profiles[name] = dict(type=dtype, nonnull=n, distinct=distinct)
                if name.endswith("_id"):
                    keys.append((table, name))
            total, unique = db.execute(f"SELECT count(*), count(DISTINCT t) FROM {_quote(table)} t").fetchone()
            tables[table] = dict(sha256=digest, rows=total, distinct_rows=unique, columns=profiles)
        pairs = [_relation(db, a, b) for a, b in combinations(keys, 2)]
        # Evaluate against the documented source transformations only AFTER measuring.
        for pair, (a, b) in zip(pairs, combinations(keys, 2), strict=True):
            pair["same_source_by_construction"] = _FILES[a[0]].parent == _FILES[b[0]].parent
        line_keys = db.execute("SELECT count(DISTINCT (invoice_id, sku)) FROM line_items").fetchone()[0]
    return dict(duckdb_version=duckdb.__version__, tables=tables, id_pairs=pairs,
                distinct_invoice_sku_pairs=line_keys)


if __name__ == "__main__":
    print(json.dumps(_report(), indent=2))
