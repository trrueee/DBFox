"""External human-operated Pandas format adapter; never executes packet source."""
from hashlib import sha256
from time import time

from dlcs.dbfox_data.backend.python_exchange_wire import (
    BYTE_LIMIT, CELL_LIMIT, ROW_LIMIT, canonical_json, digest, encode, strict_json, unpack_table, validate_schema,
)


def open_packet(document):
    import pandas as pd
    packet = strict_json(document)
    if (type(packet) is not dict or set(packet) != {
        "format", "exchange_id", "program_sha256", "program", "inputs", "expires_at", "packet_sha256",
    } or packet["format"] != "dbfox.python.inputs.v1"):
        raise ValueError("Not a DBFox Python exchange packet.")
    body = {key: value for key, value in packet.items() if key != "packet_sha256"}
    if (digest(body) != packet["packet_sha256"] or time() >= packet["expires_at"]
            or sha256(packet["program"].encode()).hexdigest() != packet["program_sha256"]
            or not isinstance(packet["inputs"], list) or not 1 <= len(packet["inputs"]) <= 4):
        raise ValueError("Packet hash, source hash or expiry mismatch.")
    frames = {}
    for item in packet["inputs"]:
        alias = item["binding"]["alias"]
        if alias in frames or digest(item["table"]) != item["sha256"]:
            raise ValueError("Duplicate alias or table hash mismatch.")
        schema, rows = unpack_table(item["table"])
        if len(rows) != item["binding"]["input_rows"]:
            raise ValueError("Input size differs from the frozen binding.")
        frames[alias] = pd.DataFrame(rows, columns=[name for name, _ in schema], dtype=object)
    return packet, frames


def pack_output(packet, frame, columns):
    import numpy as np
    import pandas as pd
    schema = validate_schema(columns)
    if list(frame.columns) != [name for name, _ in schema]:
        raise ValueError("Frame columns must match the declared schema.")
    if len(frame) > min(ROW_LIMIT, CELL_LIMIT // len(schema)):
        raise ValueError("Exceeds row or cell budget.")

    def cell(value, dtype):
        if value is pd.NA or value is pd.NaT:
            value = None
        if isinstance(value, pd.Timestamp):
            if value.nanosecond:
                raise ValueError("Sub-microsecond timestamps would lose precision.")
            value = value.to_pydatetime()
        if isinstance(value, np.generic):
            value = value.item()
        return encode(value, dtype)

    rows = []
    used = len(canonical_json(columns))
    for row in frame.itertuples(index=False, name=None):
        encoded = [cell(value, dtype) for value, (_, dtype) in zip(row, schema, strict=True)]
        used += len(canonical_json(encoded)) + 1
        if used > BYTE_LIMIT:
            raise ValueError("Exceeds portable byte budget.")
        rows.append(encoded)
    table = {"columns": columns, "rows": rows}
    return canonical_json({"format": "dbfox.python.output.v1", "exchange_id": packet["exchange_id"],
                           "packet_sha256": packet["packet_sha256"], "program_sha256": packet["program_sha256"],
                           "table_sha256": digest(table), "table": table})
