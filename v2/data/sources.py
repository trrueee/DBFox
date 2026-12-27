"""Read local sources and materialize typed, revision-specific Parquet files."""
from __future__ import annotations

from contextlib import closing
import csv
import datetime as dt
from decimal import Decimal
import hashlib
import itertools
from pathlib import Path
import re
import sqlite3

import duckdb


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def digest(path: Path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def snapshot_path(source, index):
    table = source["tables"][index]
    path = Path(".dbfox/data/sources") / source["revision"] / f"{index}.parquet"
    if digest(path) != table["checksum"]:
        raise ValueError(f"Imported data damaged for {source['source_id']}.{table['table']}")
    return path


def parquet_files(folder):
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() == ".parquet"
                   and not p.name.startswith(".") and p.is_file() and not p.is_symlink())
    if not files:
        raise ValueError("Choose a folder with at least one Parquet file")
    return files


def fingerprint(path: Path):
    if path.is_dir():
        h = hashlib.sha256()
        for file in parquet_files(path):
            h.update(file.name.encode())
            h.update(bytes.fromhex(digest(file)))
        return h.hexdigest()
    files = [path]
    if path.suffix.lower() in {".sqlite", ".db", ".sqlite3"}:
        wal = Path(str(path) + "-wal")
        if wal.exists():
            files.append(wal)
    return ":".join(map(digest, files))


def source_path(path):
    root = Path.cwd()
    file = Path(path).resolve(strict=True)
    if not file.is_relative_to(root) or file.is_relative_to(root / ".dbfox") or not (file.is_file() or file.is_dir()):
        raise ValueError("Choose a local source inside this workspace and outside .dbfox")
    return file


def identifier(name):
    name = re.sub(r"[^\w]+", "_", name, flags=re.UNICODE).strip("_")
    if not name:
        return "src"
    if name[0].isdigit() or name.lower() in {"temp", "system", "main", "memory", "information_schema"}:
        name = "src_" + name
    return name.lower()


def columns(relation):
    names = relation.columns
    if len(set(n.casefold() for n in names)) != len(names) or any(not n.strip() for n in names):
        raise ValueError("Use unique, nonempty column names or explicit SQL aliases")
    return [{"name": n, "type": str(t)} for n, t in zip(names, relation.types, strict=True)]


def write_relation(relation, dest):
    """Stream Arrow batches. Native DuckDB COPY would write HUGEINT as DOUBLE."""
    import pyarrow.parquet as pq

    columns(relation)
    reader = relation.to_arrow_reader(65536)
    count = 0
    with pq.ParquetWriter(dest, reader.schema, compression="zstd") as writer:
        for batch in reader:
            writer.write_batch(batch)
            count += len(batch)
    return count


def delimited(db, file, delimiter):
    with file.open(encoding="utf-8-sig", newline="") as stream:
        names = next(csv.reader(stream, delimiter=delimiter), [])
        if not names or any(not n.strip() for n in names) or len(set(n.casefold() for n in names)) != len(names):
            raise ValueError("Expected unique, nonempty column names in the first row")
    opts = dict(header=True, delimiter=delimiter, sample_size=-1, hive_partitioning=False)
    relation = db.read_csv(str(file), **opts)
    # DuckDB infers DOUBLE for decimal literals. Pick the exact scale from the
    # original strings before conversion, preserving scientific notation as DOUBLE.
    floats = [n for n, t in zip(relation.columns, relation.types) if str(t) == "DOUBLE"]
    if not floats:
        return relation
    stats = []
    for field in floats:
        name = quote(field)
        stats.extend([
            f"bool_and(regexp_full_match({name}, '[+-]?[0-9]+([.][0-9]+)?'))",
            f"max(length(split_part(ltrim({name}, '+-'), '.', 1)))",
            f"max(length(split_part({name}, '.', 2)))",
        ])
    raw = db.read_csv(str(file), all_varchar=True, **opts)
    widths = iter(raw.aggregate(", ".join(stats)).fetchone())
    types = {}
    for field in floats:
        exact, integral, scale = next(widths), next(widths), next(widths)
        if exact:
            precision = integral + scale
            types[field] = f"DECIMAL({max(18, precision)},{scale})" if precision <= 38 else "VARCHAR"
    return db.read_csv(str(file), dtype=types, **opts) if types else relation


def write_rows(names, rows, dest, declared=None):
    """SQLite and workbooks have dynamic types. Never silently narrow later rows."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    if len({x.casefold() for x in names}) != len(names) or any(not n.strip() for n in names):
        raise ValueError("Expected unique, nonempty column names")
    writer = None
    count = 0
    try:
        while True:
            batch = list(itertools.islice(rows, 32768))
            if not batch and count:
                break
            arrays = []
            for i, name in enumerate(names):
                values = [row[i] for row in batch]
                if declared and re.fullmatch(r"(?:DECIMAL|NUMERIC)\(\d+,\s*\d+\)", declared[i], re.I):
                    precision, scale = map(int, re.findall(r"\d+", declared[i]))
                    col = pa.array([Decimal(str(v)) if v is not None else None for v in values],
                                   type=pa.decimal128(precision, scale))
                else:
                    col = pa.array(values)
                if (col.type == pa.null() and not count) and declared:
                    field = declared[i].upper()
                    typ = pa.int64() if "INT" in field else pa.float64() if field == "REAL" else pa.string()
                    col = pa.nulls(len(values), type=typ)
                arrays.append(col)
            table = pa.Table.from_arrays(arrays, names=names)
            if writer is None:
                writer = pq.ParquetWriter(dest, table.schema, compression="zstd")
            if table.schema != writer.schema:
                # Only null-only batches may inherit an earlier type. DuckDB/Arrow
                # may otherwise truncate, e.g. a later timestamp to a date.
                if any(a.type != b.type and a.type != pa.null()
                       for a, b in zip(table.schema, writer.schema)):
                    raise ValueError("Mixed column types across batches. Normalize the source before importing.")
                table = table.cast(writer.schema)
            writer.write_table(table)
            count += len(batch)
            if not batch:
                break
    finally:
        if writer:
            writer.close()
    return count


def snapshot(file: Path, folder: Path, source_id: str):
    """Only the import step reads the supplied file. Model SQL gets Arrow datasets."""
    tables = []
    suffix = file.suffix.lower()
    with duckdb.connect(config={"autoinstall_known_extensions": False}) as db:
        def save(name, *, relation=None, names=None, rows=None, declared=None, keys=None, relations=None):
            if any(t["table"].casefold() == name.casefold() for t in tables):
                raise ValueError(f"Duplicate table name {name}")
            dest = folder / f"{len(tables)}.parquet"
            if relation is not None:
                count = write_relation(relation, dest)
            else:
                count = write_rows(names, rows, dest, declared)
            tables.append({
                "table": name,
                "columns": columns(db.read_parquet(str(dest))),
                "total": count,
                "keys": keys or [],
                "relations": relations or [],
                "checksum": digest(dest),
            })

        if file.is_dir():
            for part in parquet_files(file):
                if any(c in str(part) for c in "*?["):
                    raise ValueError("Rename paths containing glob characters before importing")
                save(part.stem, relation=db.read_parquet(str(part), hive_partitioning=False))
        elif suffix in {".sqlite", ".sqlite3", ".db"}:
            with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as con:
                con.execute("PRAGMA trusted_schema = OFF")
                con.execute("BEGIN")
                for (name,) in con.execute(
                    "SELECT name FROM pragma_table_list WHERE schema='main' AND type='table' "
                    "AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name"
                ):
                    info = list(con.execute("SELECT name,type,pk FROM pragma_table_xinfo(?) WHERE hidden!=1", (name,)))
                    keys = [k for k, _, n in sorted(info, key=lambda c: c[2]) if n]
                    links = []
                    for number, seq, target, col, other in con.execute(
                        'SELECT id,seq,"table","from","to" FROM pragma_foreign_key_list(?) ORDER BY id,seq',
                        (name,),
                    ):
                        # REFERENCES parent may omit the column list, including composite keys.
                        if not other:
                            key = con.execute("SELECT name FROM pragma_table_xinfo(?) WHERE pk=?",
                                              (target, seq + 1)).fetchone()
                            if not key:
                                continue
                            other = key[0]
                        links.append(dict(column=col, source_id=source_id, table=target, target_column=other,
                                          kind="foreign_key", constraint=number))
                    save(name, names=[c[0] for c in info], declared=[c[1] for c in info],
                         rows=con.execute("SELECT * FROM " + quote(name)), keys=keys, relations=links)
        elif suffix == ".duckdb":
            with duckdb.connect(str(file), read_only=True, config={"enable_external_access": False}) as con:
                for schema, name in con.execute(
                    "SELECT schema_name,table_name FROM duckdb_tables() WHERE NOT internal ORDER BY 1,2"
                ).fetchall():
                    prefix = "" if schema == "main" else schema + "."
                    keys = []
                    links = []
                    for number, kind, cols, target, targets in con.execute(
                        "SELECT constraint_index,constraint_type,constraint_column_names,referenced_table,referenced_column_names "
                        "FROM duckdb_constraints() WHERE schema_name=? AND table_name=?", [schema, name]
                    ).fetchall():
                        if kind == "PRIMARY KEY":
                            keys.extend(cols)
                        if kind == "FOREIGN KEY":
                            links.extend({"column": col, "source_id": source_id, "table": prefix + target,
                                          "target_column": other, "kind": "foreign_key", "constraint": number}
                                         for col, other in zip(cols, targets))
                    relation = con.table(quote(schema) + "." + quote(name))
                    save(prefix + name, relation=relation, keys=keys, relations=links)
        elif suffix == ".xlsx":
            from openpyxl import load_workbook
            with closing(load_workbook(file, read_only=True, data_only=True, keep_links=False)) as book:
                for sheet in book.worksheets:
                    rows = iter(sheet.values)
                    header = next(rows, ())
                    if not any(header):
                        continue
                    names = [str(n).strip() if n is not None else "" for n in header]
                    save(sheet.title, names=names, rows=rows)
        elif suffix in {".csv", ".tsv", ".parquet", ".json", ".jsonl", ".ndjson"}:
            if any(c in str(file) for c in "*?["):
                raise ValueError("Rename paths containing glob characters before importing")
            if suffix in {".csv", ".tsv"}:
                relation = delimited(db, file, "\t" if suffix == ".tsv" else ",")
            elif suffix == ".parquet":
                relation = db.read_parquet(str(file), hive_partitioning=False)
            else:
                relation = db.read_json(str(file), sample_size=-1)
            save("data", relation=relation)
        else:
            raise ValueError("Expected SQLite, DuckDB, CSV, TSV, Parquet, JSON, JSONL or XLSX")
    if not tables:
        raise ValueError("No readable tables in source")
    return {"source_id": source_id, "path": file.relative_to(Path.cwd()).as_posix(), "tables": tables,
            "revision": folder.name, "created_at": dt.datetime.now(dt.timezone.utc).isoformat()}
