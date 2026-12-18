"""Offline interoperability probe with public UCI data and optional analysis libraries."""
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import duckdb

from dbfox_dlc_api import AttachmentResourceHandle
from dlcs.dbfox_data.backend.dataset_compute import ComputeRequest, NamedInput, prepare_compute_bundle
from dlcs.dbfox_data.backend.store import DataStateStore
from dlcs.dbfox_data.backend.tabular_file import TabularFileService
from dlcs.dbfox_data.backend.workbook_query import open_workbook_query, write_dataset_parquet


def prepare(service, path):
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return service.prepare(AttachmentResourceHandle(
        id=path.stem, session_id="probe", project_id="research", display_name=path.name,
        media_type="application/vnd.apache.parquet", byte_count=path.stat().st_size,
        content_sha256=digest, path=path,
    ))


def exercise(root):
    import pandas as pd
    import polars as pl
    import pyarrow as pa
    import pyarrow.parquet as pq

    # Fixed fixture SQL only. Read the public dataset once to construct a
    # per-invoice aggregate within the existing prepared-file limits.
    retail = Path(".dbfox/commerce/retail")
    amounts = root / "amounts.parquet"
    with duckdb.connect() as db:
        db.read_parquet(str(retail / "line_items.parquet")).create_view("lines")
        db.sql("""SELECT invoice_id, count(*) AS n, min(issued_day) AS first_day,
                         sum(units * price_mills)::DECIMAL(30,3) AS total_mills
                  FROM lines GROUP BY invoice_id""").write_parquet(str(amounts))
        expected = db.execute("SELECT count(*), sum(units * price_mills) FROM lines").fetchone()
        db.read_parquet(str(retail / "invoices.parquet")).create_view("invoices")
        markets = db.execute("""SELECT market, count(*), sum(units * price_mills)
            FROM invoices JOIN lines USING(invoice_id) GROUP BY market ORDER BY market""").fetchall()

    store = DataStateStore(root / "state")
    service = TabularFileService(store)
    inputs = [prepare(service, path) for path in (retail / "invoices.parquet", amounts)]
    request = ComputeRequest(
        language="sql", inputs=tuple(NamedInput(alias=f"s{i}", database_id=h.id,
                                                resource_version=h.scope_version)
                                     for i, h in enumerate(inputs, 1)),
        program="""SELECT market, SUM(n), SUM(total_mills) FROM s1 JOIN s2 USING(invoice_id)
                   GROUP BY market ORDER BY market""",
    )
    start = perf_counter()
    bundle, compiled = prepare_compute_bundle(store, request, inputs, cancelled=lambda: False)
    print("bound rows", bundle.row_count, "bytes", bundle.byte_count, "seconds", round(perf_counter()-start, 3))

    # Only the hard-coded public fixture program above, no agent/user input.
    with open_workbook_query(bundle) as db:
        assert db.execute(compiled).fetchall() == markets
    print("verified market groups", len(markets))

    # The product's export primitive, never the internal combined table.
    exported = inputs[1].path.with_suffix(".parquet")
    write_dataset_parquet(inputs[1], exported, "SELECT invoice_id, n, first_day, total_mills FROM main.data")
    frame = pd.read_parquet(exported, dtype_backend="pyarrow")
    lazy = pl.scan_parquet(exported)
    with pq.ParquetFile(exported) as parquet, duckdb.connect() as db:
        reader = pa.RecordBatchReader.from_batches(parquet.schema_arrow, parquet.iter_batches(batch_size=2048))
        db.register("batches", reader)
        actual = db.execute("SELECT sum(n), sum(total_mills) FROM batches").fetchone()
        assert actual == expected
    assert (frame.n.sum(), frame.total_mills.sum()) == expected
    assert lazy.select(pl.col("n").sum(), pl.col("total_mills").sum()).collect().row(0) == expected
    assert len(frame) == inputs[1].row_count
    print("export rows", len(frame), "bytes", exported.stat().st_size, "verified", expected)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        exercise(Path(folder))
