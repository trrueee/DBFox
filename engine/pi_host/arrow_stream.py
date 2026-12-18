"""Encode native read cursors without routing table rows through Pi or JSON."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID


def _column(pa, values, expected, description, dialect):
    # SQLite can change type mid-column. Never silently convert floats to
    # integers, decimals to floats, or later non-null values to Arrow nulls.
    values = [bytes(v) if isinstance(v, memoryview) else str(v) if isinstance(v, UUID) else v for v in values]
    present = [v for v in values if v is not None]
    if present and any(type(v) is not type(present[0]) for v in present):
        raise ValueError("Mixed result types")
    if present and isinstance(present[0], datetime):
        aware = present[0].tzinfo is not None
        if any((v.tzinfo is not None) != aware for v in present):
            raise ValueError("Mixed aware and naive timestamps")
        if aware:
            values = [v.astimezone(UTC) if v is not None else None for v in values]
    if expected is None and dialect in ("postgresql", "mysql"):
        code = description[1]
        if dialect == "postgresql":
            expected = {
                16: pa.bool_(), 17: pa.binary(), 20: pa.int64(), 21: pa.int16(), 23: pa.int32(),
                25: pa.string(), 700: pa.float32(), 701: pa.float64(), 1042: pa.string(), 1043: pa.string(),
                1082: pa.date32(), 1083: pa.time64("us"), 1114: pa.timestamp("us"),
                1184: pa.timestamp("us", tz="UTC"), 2950: pa.string(),
            }.get(code)
        if (dialect == "postgresql" and code == 1700) or (dialect == "mysql" and code in (0, 246)):
            precision, scale = description[4], description[5]
            if precision and scale is not None and 0 < precision <= 76 and 0 <= scale <= precision:
                expected = pa.decimal256(precision, scale) if precision > 38 else pa.decimal128(precision, scale)
    if not present and expected is not None:
        return pa.nulls(len(values), type=expected)
    if expected is not None:
        if pa.types.is_decimal(expected) and not isinstance(present[0], Decimal):
            raise ValueError("Inconsistent decimal type")
        if pa.types.is_integer(expected) and type(present[0]) is not int:
            raise ValueError("Inconsistent integer type")
        if pa.types.is_floating(expected) and type(present[0]) is not float:
            raise ValueError("Inconsistent floating type")
        if any(check(expected) for check in (pa.types.is_decimal, pa.types.is_integer, pa.types.is_floating)):
            return pa.array(values, type=expected, safe=True)
    array = pa.array(values)
    if expected is not None and array.type != expected:
        raise ValueError("Result type changed between batches")
    return array


def batches(cursor, dialect):
    import pyarrow as pa

    if dialect == "duckdb":
        reader = cursor.to_arrow_reader(8192)
        try:
            yield reader.schema
            yield from reader
        finally:
            reader.close()
        return
    # PostgreSQL named cursors supply description only after the first fetch.
    rows = cursor.fetchmany(4096)
    description = cursor.description
    names = [column[0] for column in description]
    schema = None
    while True:
        arrays = [_column(pa, [row[i] for row in rows], schema[i].type if schema is not None else None,
                          column, dialect) for i, column in enumerate(description)]
        batch = pa.RecordBatch.from_arrays(arrays, names=names)
        if schema is None:
            schema = batch.schema
            yield schema
        if not rows:
            break
        yield batch
        rows = cursor.fetchmany(4096)
        if not rows:
            break


def encode(cursor, dialect, sink, format, checkpoint, metadata):
    import pyarrow as pa
    import pyarrow.parquet as pq

    stream = batches(cursor, dialect)
    try:
        original = next(stream)
        schema = original.with_metadata({**(original.metadata or {}), **metadata})
        if len(set(schema.names)) != len(schema):
            raise ValueError("Duplicate result names")
        checkpoint()
        factory = pa.ipc.new_stream if format == "arrow" else pq.ParquetWriter
        with factory(sink, schema) as writer:
            for batch in stream:
                checkpoint()
                writer.write_batch(batch)
    finally:
        stream.close()
