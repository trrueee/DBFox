"""Run trusted workspace code in a fresh interpreter, away from the NDJSON stream."""
import json
from decimal import getcontext
from pathlib import Path
import sys

import pandas as pd
import pyarrow as pa

payload = json.load(sys.stdin)
sys.path.insert(0, str(Path.cwd()))
frames = {k: pd.read_parquet(path, dtype_backend="pyarrow") for k, path in payload["frames"].items()}
# Arrow's decimal128(38, s) + integer requires precision 39 even for tiny sums.
# Use exact Python Decimal arithmetic on these columns, keeping nullable integer
# and date columns backed by Arrow.
getcontext().prec = 76
for frame in frames.values():
    for name, dtype in frame.dtypes.items():
        if isinstance(dtype, pd.ArrowDtype) and pa.types.is_decimal(dtype.pyarrow_dtype):
            frame[name] = frame[name].astype(object)
namespace = {"frames": frames, "pd": pd, "__name__": "__main__"}
exec(compile(payload["code"], "<workspace>", "exec"), namespace)
if "result" in namespace:
    result = namespace["result"]
    if isinstance(result, pd.Series):
        result = result.to_frame()
    if not isinstance(result, pd.DataFrame):
        raise TypeError("Assign a pandas DataFrame or Series to result")
    if not len(result.columns):
        raise ValueError("Result needs at least one column")
    result.to_parquet(payload["dest"], engine="pyarrow", index=False, compression="zstd")
