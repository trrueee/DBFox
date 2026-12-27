"""Stream one verified result into a new file chosen by the workspace user."""
import csv
from io import TextIOWrapper
import json
from pathlib import Path
import shutil

import pyarrow.parquet as pq

from compute import cell, result
from sources import digest


def rows(meta):
    with pq.ParquetFile(meta["path"]) as data:
        for batch in data.iter_batches(batch_size=4096):
            for row in zip(*(col.to_pylist() for col in batch.columns)):
                yield [cell(v) for v in row]


def workbook(out, meta, names):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell

    if len(names) > 16384 or meta["total"] > 1048575:
        raise ValueError("This result exceeds one Excel sheet. Choose Parquet or CSV.")
    book = Workbook(write_only=True)
    sheet = book.create_sheet("Data")

    def literal(value):
        if type(value) is int and abs(value) >= 10**15:
            value = str(value)
        if isinstance(value, str):
            if len(value) > 32767:
                raise ValueError("Cell too long for Excel. Choose Parquet or JSONL.")
            c = WriteOnlyCell(sheet, value=value)
            c.data_type = "s"
            return c
        return value

    try:
        sheet.append([literal(name) for name in names])
        for row in rows(meta):
            sheet.append([literal(v) for v in row])
        book.save(out)
    finally:
        book.close()


def delimited(out, meta, names, fmt):
    # CSV and TSV commonly open in spreadsheets. Keep formula-like strings literal.
    def literal(value):
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value

    with TextIOWrapper(out, encoding="utf-8" if fmt == "jsonl" else "utf-8-sig", newline="") as text:
        if fmt == "jsonl":
            for row in rows(meta):
                text.write(json.dumps(dict(zip(names, row)), ensure_ascii=False, allow_nan=False) + "\n")
        else:
            writer = csv.writer(text, delimiter="\t" if fmt == "tsv" else ",")
            writer.writerow(list(map(literal, names)))
            for row in rows(meta):
                writer.writerow([literal(v) if col["type"] == "VARCHAR" else v
                                 for col, v in zip(meta["columns"], row)])


def result_export(db, id, path):
    meta = result(db, id)
    dest = Path(path).resolve()
    root = Path.cwd()
    if not dest.is_relative_to(root) or dest.is_relative_to(root / ".dbfox"):
        raise ValueError("Save inside this workspace and outside .dbfox")
    fmt = dest.suffix.lower()[1:]
    if fmt not in {"csv", "tsv", "jsonl", "parquet", "xlsx"}:
        raise ValueError("Use a .csv, .tsv, .jsonl, .parquet or .xlsx filename")
    names = [c["name"] for c in meta["columns"]]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("xb") as out:
        try:
            if fmt == "parquet":
                with open(meta["path"], "rb") as source:
                    shutil.copyfileobj(source, out)
            elif fmt == "xlsx":
                workbook(out, meta, names)
            else:
                delimited(out, meta, names, fmt)
        except BaseException:
            out.close()
            dest.unlink(missing_ok=True)
            raise
    return dict(id=id, path=dest.relative_to(root).as_posix(), format=fmt, total=meta["total"],
                checksum=digest(dest))
