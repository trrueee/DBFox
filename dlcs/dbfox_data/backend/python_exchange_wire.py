"""Strict, dependency-free scalar table exchange. Never executes code."""
from datetime import date, datetime, time
from decimal import Decimal
from hashlib import sha256
import json
import math
import re
from uuid import UUID

BYTE_LIMIT = 4 * 1024 * 1024
ROW_LIMIT = 20_000
CELL_LIMIT = 200_000
_INTS = {k: (-(1 << (n - 1)), (1 << (n - 1)) - 1) for k, n in
         zip(("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT"), (8, 16, 32, 64, 128))}
_INTS.update({k: (0, (1 << n) - 1) for k, n in
              zip(("UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT"), (8, 16, 32, 64))})
_DECIMAL = re.compile(r"DECIMAL\(([1-9][0-9]?),([0-9]{1,2})\)")
_EXACT = re.compile(r"-?(?:0|[1-9][0-9]{0,38})(?:\.[0-9]{1,38})?")
_FLOAT = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?")
_OTHER = {"VARCHAR", "BOOLEAN", "DOUBLE", "FLOAT", "DATE", "TIME", "TIME WITH TIME ZONE",
          "TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "UUID", "BLOB"}


def canonical_json(value):
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(payload) > BYTE_LIMIT:
        raise ValueError("Portable table exceeds four MiB.")
    return payload


def digest(value):
    return sha256(canonical_json(value).encode("ascii")).hexdigest()


def strict_json(payload):
    if len(payload.encode()) > BYTE_LIMIT:
        raise ValueError("Portable table exceeds four MiB.")

    def unique(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("Duplicate mapping key")
        return result

    def reject(_value):
        raise ValueError("Non-finite JSON number")

    return json.loads(payload, object_pairs_hook=unique, parse_constant=reject)


def validate_schema(columns):
    if type(columns) is not list or not 0 < len(columns) <= 128:
        raise ValueError("Requires 1–128 columns.")
    names = set()
    result = []
    for col in columns:
        if type(col) is not dict or set(col) != {"name", "type"}:
            raise ValueError("Column requires name and native type.")
        name, dtype = col["name"], col["type"]
        if (type(name) is not str or not name.strip() or len(name) > 256 or "\x00" in name
                or name.casefold() in names or type(dtype) is not str):
            raise ValueError("Invalid or duplicate column.")
        name.encode()
        names.add(name.casefold())
        match = _DECIMAL.fullmatch(dtype)
        if dtype not in _OTHER and dtype not in _INTS and not (match and 0 <= int(match[2]) <= int(match[1]) <= 38):
            raise ValueError("Unsupported column type.")
        result.append((name, dtype))
    return tuple(result)


def decode(value, dtype):
    if value is None:
        return None
    if dtype == "BOOLEAN":
        if type(value) is not bool:
            raise ValueError("Expected a JSON boolean.")
        return value
    if type(value) is not str or len(value) > 262_144:
        raise ValueError("Expected portable text.")
    if dtype == "VARCHAR":
        value.encode()
        return value
    if dtype == "BLOB":
        if not re.fullmatch(r"(?:[0-9a-f]{2})*", value):
            raise ValueError("Expected hexadecimal.")
        return bytes.fromhex(value)
    if dtype in _INTS:
        if not _EXACT.fullmatch(value) or "." in value:
            raise ValueError("Invalid integer.")
        result = int(value)
        low, high = _INTS[dtype]
        if not low <= result <= high:
            raise ValueError("Integer outside type.")
        return result
    if match := _DECIMAL.fullmatch(dtype):
        if not _EXACT.fullmatch(value):
            raise ValueError("Invalid fixed-point decimal.")
        precision, scale = int(match[1]), int(match[2])
        digits, _, fraction = value.lstrip("-").partition(".")
        if len(digits.lstrip("0")) > precision - scale or len(fraction) > scale:
            raise ValueError("Decimal would overflow or round.")
        return Decimal(value)
    if dtype in ("FLOAT", "DOUBLE"):
        if not _FLOAT.fullmatch(value):
            raise ValueError("Invalid float.")
        result = float(value)
        if not math.isfinite(result) or (dtype == "FLOAT" and abs(result) > 3.4028234663852886e38):
            raise ValueError("Float outside type.")
        return result
    if dtype == "UUID":
        result = UUID(value)
        if str(result) != value:
            raise ValueError("UUID must be canonical.")
        return result
    if dtype == "DATE":
        result = date.fromisoformat(value)
    elif dtype.startswith("TIMESTAMP"):
        result = datetime.fromisoformat(value)
    elif dtype.startswith("TIME"):
        result = time.fromisoformat(value)
    else:
        raise ValueError("Unsupported type.")
    if (result.isoformat() != value or (dtype != "DATE" and
            (result.utcoffset() is not None) != dtype.endswith("WITH TIME ZONE"))):
        raise ValueError("Expected canonical ISO date/time.")
    return result


def encode(value, dtype):
    if value is None or type(value) is bool:
        encoded = value
    elif type(value) in (datetime, date, time):
        encoded = value.isoformat()
    elif isinstance(value, Decimal):
        encoded = format(value, "f")
    elif isinstance(value, (bytes, memoryview)):
        encoded = bytes(value).hex()
    else:
        encoded = str(value)
    decode(encoded, dtype)
    return encoded


def unpack_table(table, checkpoint=lambda: None):
    if type(table) is not dict or set(table) != {"columns", "rows"}:
        raise ValueError("Expected columns and rows.")
    schema = validate_schema(table["columns"])
    wire = table["rows"]
    if type(wire) is not list or len(wire) > min(ROW_LIMIT, CELL_LIMIT // len(schema)):
        raise ValueError("Portable row/cell limit exceeded.")
    rows = []
    for row in wire:
        checkpoint()
        if type(row) is not list or len(row) != len(schema):
            raise ValueError("Row does not match schema.")
        rows.append(tuple(decode(cell, dtype) for cell, (_, dtype) in zip(row, schema, strict=True)))
    return schema, rows
