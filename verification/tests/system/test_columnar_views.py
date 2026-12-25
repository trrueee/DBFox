import importlib
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from verification.tests.system.test_workspace_mutation_safety import workspace  # noqa: F401


@pytest.mark.parametrize("extension", ["parquet", "ipc", "arrow"])
def test_scoped_columnar_page(workspace, extension):
    root, store, ref, service = workspace
    api = importlib.import_module(service.__package__ + ".columnar")
    path = root / ("input." + extension)
    table = pa.table({"key": [2**54, 2**54, 2], "amount": [Decimal("0.12"), Decimal("0.21"), Decimal("0.01")],
                      'x"y': [1, 2, 3]})
    if extension == "parquet":
        pq.write_table(table, path)
    else:
        writer = pa.ipc.new_file if extension == "ipc" else pa.ipc.new_stream
        with path.open("wb") as file, writer(file, table.schema) as stream:
            stream.write_table(table, max_chunksize=1)
    request = api.PageRequest(binding_generation=ref.version, path=path.name, page=1, page_size=1,
                              fields=["key"], measures={"total": {"op": "sum", "field": "amount"}},
                              filters=[{"field": 'x"y', "operator": "gte", "value": 1}],
                              sort=[{"field": "total", "direction": "desc"}])
    bound = store.resolve(ref)
    first = api.read_page(bound, request)
    assert first.total == 2 and first.rows == [{"key": str(2**54), "total": "0.33"}]
    request.version = first.version
    request.page = 2
    assert api.read_page(bound, request).rows == [{"key": 2, "total": "0.01"}]
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="Version"):
        api.read_page(bound, request)
    request.path = "../outside.parquet"
    with pytest.raises(service.WorkspaceError):
        api.read_page(bound, request)

def test_complete_series_filtered_summary_and_reservoir(workspace):
    root, store, ref, service = workspace
    api = importlib.import_module(service.__package__ + ".columnar")
    path = root / "sequence.parquet"
    pq.write_table(pa.table({"n": list(range(1200))}), path)
    request = api.PageRequest(binding_generation=ref.version, path=path.name, page=1, page_size=20,
                              fields=["n"], filters=[{"field": "n", "operator": "gte", "value": 100}],
                              delivery="complete", sort=[{"field": "n", "direction": "desc"}])
    bound = store.resolve(ref)
    series = api.read_page(bound, request)
    assert series.total == len(series.rows) == 1100
    assert series.rows[-1] == {"n": 100}
    sample = api.read_page(bound, request.model_copy(update={"delivery": "sample", "sample_size": 50}))
    assert sample.total == 1100 and len(sample.rows) == 50
    values = [row["n"] for row in sample.rows]
    assert values == sorted(set(values), reverse=True) and min(values) >= 100
    summary = api.PageRequest(binding_generation=ref.version, path=path.name, page=1, page_size=20,
                              fields=[], filters=request.filters, delivery="complete",
                              measures={"total": {"op": "sum", "field": "n"}})
    assert api.read_page(bound, summary).rows == [{"total": sum(range(100, 1200))}]
