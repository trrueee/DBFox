"""Build local, reproducible Parquet sources from two pinned public UCI archives.

Reference numbers come from Python over source rows, independently of the SQL.
No customer IDs, original invoice numbers or product descriptions leave the reader.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from decimal import Decimal
from hashlib import file_digest
from io import BytesIO, TextIOWrapper
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import duckdb
from openpyxl import load_workbook

SOURCES = {
    "retail": {
        "citation": "Chen, D. (2015). Online Retail. UCI Machine Learning Repository.",
        "doi": "https://doi.org/10.24432/C5BW33",
        "license": "https://creativecommons.org/licenses/by/4.0/",
        "sha256": "f5385cbb54bbebf7196389109c6b0621faab0c304e3702548165e71c84aede8b",
        "changes": "Split invoices/lines, renumber invoices, omit names and customer IDs, use date and GBP mills.",
    },
    "visits": {
        "citation": "Sakar, C. & Kastro, Y. (2018). Online Shoppers Purchasing Intention Dataset. UCI.",
        "doi": "https://doi.org/10.24432/C5F88Q",
        "license": "https://creativecommons.org/licenses/by/4.0/",
        "sha256": "2972e6184d3ad7beaaa831d9fc2b059dc3ee29df69d1ec593c466a5cd8485d14",
        "changes": "Add a row key, select features, split sessions/engagement and take a deterministic subsample.",
    },
}
TABLES = {
    "retail": {
        "invoices": "invoice_id BIGINT, market VARCHAR, cancelled BOOLEAN, known_buyer BOOLEAN",
        "line_items": "invoice_id BIGINT, sku VARCHAR, units BIGINT, price_mills BIGINT, issued_day DATE",
    },
    "visits": {
        "sessions": "session_id BIGINT, visit_month VARCHAR, visitor_type VARCHAR, weekend BOOLEAN, "
                    "traffic_source INTEGER, purchased BOOLEAN",
        "engagement": "session_id BIGINT, product_pages INTEGER, admin_pages INTEGER, info_pages INTEGER, "
                      "browser INTEGER, region INTEGER",
    },
}
GLOSSARY = {
    "retail": (
        "invoices 每行一张单据，market 是国家，cancelled 标记撤销，known_buyer 表示有客户记录。"
        "line_items 每行一条商品明细，sku 是商品代码，units 是带符号件数，price_mills 是千分之一英镑单价，"
        "issued_day 是该行日期。两表用 invoice_id 关联。"
    ),
    "visits": (
        "sessions 每行一次访问，visit_month 是月份缩写，visitor_type 为 New_Visitor、Returning_Visitor 或 Other，"
        "weekend 表示周末，traffic_source 是渠道编号，purchased 是是否成交的布尔值。"
        "engagement 每行一组浏览信息，product_pages、admin_pages、info_pages 分别统计商品页、管理页、"
        "信息页数量，browser 和 region 是浏览器和地区编号。两表按 session_id 一一关联。"
    ),
}


def sha(path: Path) -> str:
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def mills(price) -> int:
    scaled = Decimal(str(price)) * 1000
    if scaled != int(scaled):
        raise ValueError("Unexpected precision in UnitPrice")
    return int(scaled)


def read_retail(archive: Path, temp: Path) -> dict:
    with ZipFile(archive) as z:
        book = load_workbook(BytesIO(z.read("Online Retail.xlsx")), read_only=True, data_only=True)
    bills, skus = {}, set()
    totals = Counter()
    try:
        with (temp / "line_items.csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            rows = book.active.values
            if next(rows) != ("InvoiceNo", "StockCode", "Description", "Quantity", "InvoiceDate",
                              "UnitPrice", "CustomerID", "Country"):
                raise ValueError("Unexpected Online Retail schema")
            for invoice, sku, _, qty, stamp, price, customer, country in rows:
                cancelled = str(invoice).upper().startswith("C")
                has_customer = customer is not None
                key, *facts = bills.setdefault(invoice, (len(bills) + 1, country, cancelled, has_customer))
                if facts != [country, cancelled, has_customer]:
                    raise ValueError("Inconsistent invoice grain")
                cost, day = mills(price), stamp.date().isoformat()
                writer.writerow((key, sku, qty, cost, day))
                skus.add(str(sku))
                totals["lines"] += 1
                totals["units"] += qty
                totals["gross_units"] += max(0, qty)
                totals["negative_qty"] += qty < 0
                totals["negative_price"] += cost < 0
                totals["zero_price"] += cost == 0
                totals["max_units"] = max(totals["max_units"], qty)
                totals["max_price"] = max(totals["max_price"], cost)
                totals["net_value"] += qty * cost
                totals["dec_2010"] += day.startswith("2010-12")
                totals["autumn_units"] += qty if "2011-09-01" <= day < "2011-12-01" else 0
                totals["cancel_units"] += qty if cancelled else 0
                totals["known_lines"] += has_customer
                totals["fr_value"] += qty * cost if country == "France" else 0
                totals["uk_sales"] += (country == "United Kingdom" and not cancelled)
                totals["free_units"] += qty if qty > 0 and not cost else 0
                totals["de_units"] += qty if country == "Germany" and not cancelled else 0
    finally:
        book.close()
    with (temp / "invoices.csv").open("w", encoding="utf-8", newline="") as file:
        csv.writer(file).writerows(bills.values())
    totals.update(lines_skus=len(skus), bills=len(bills), markets=len({b[1] for b in bills.values()}))
    for _, market, cancelled, known in bills.values():
        totals["cancelled"] += cancelled
        totals["anonymous"] += not known
        totals["non_uk"] += market != "United Kingdom"
        totals["fr_bills"] += market == "France"
        totals["known_sales"] += known and not cancelled
        totals["de_cancel"] += market == "Germany" and cancelled
    if totals["lines"] != 541909 or totals["bills"] != 25900:
        raise ValueError("Unexpected transaction coverage")
    return dict(totals)


def read_visits(archive: Path, temp: Path) -> tuple[dict, dict]:
    full, sample = Counter(), Counter()
    with ZipFile(archive) as z, TextIOWrapper(z.open("online_shoppers_intention.csv"), encoding="utf-8-sig") as raw, \
            (temp / "sessions.csv").open("w", encoding="utf-8", newline="") as sessions, \
            (temp / "engagement.csv").open("w", encoding="utf-8", newline="") as engagement:
        visits, pages = csv.writer(sessions), csv.writer(engagement)
        for key, row in enumerate(csv.DictReader(raw), start=1):
            weekend, sale = ({"TRUE": True, "FALSE": False}[row[k]] for k in ("Weekend", "Revenue"))
            month, visitor = row["Month"], row["VisitorType"]
            source, product, admin, info, browser, region = (
                int(row[k]) for k in ("TrafficType", "ProductRelated", "Administrative",
                                      "Informational", "Browser", "Region")
            )
            visits.writerow((key, month, visitor, weekend, source, sale))
            pages.writerow((key, product, admin, info, browser, region))
            # A second population guards against constant answers and coincidental equalities.
            for counts in (full, sample) if key % 3 == 1 else (full,):
                counts["sessions"] += 1
                counts["converted"] += sale
                counts["abandoned"] += not sale
                counts["weekend"] += weekend
                counts["new_visitors"] += visitor == "New_Visitor"
                counts["november"] += month == "Nov"
                counts["paid_weekend"] += sale and weekend
                counts["channel_two"] += source == 2 and not sale
                counts["returning"] += sale and visitor == "Returning_Visitor"
                counts["product_views"] += product
                counts["browsing"] += product >= 10
                counts["no_info"] += info == 0 and admin == 0
                counts["regional"] += region == 1 and browser == 2
                counts["all_views"] += product + admin + info
                counts["deep_buyers"] += sale and product >= 20
                counts["paid_views"] += product if sale else 0
                counts["region_weekend"] += region == 1 and weekend
                counts["weekdays"] += not weekend and sale and info > 0
                counts["first_read"] += info if visitor == "New_Visitor" else 0
                counts["lost"] += not sale and admin > 0 and source == 2
    if full["sessions"] != 12330 or full["converted"] != 1908 or sample["sessions"] != 4110:
        raise ValueError("Unexpected Online Shoppers class counts")
    return dict(full), dict(sample)


def materialize(sources: Path, out: Path) -> str:
    if out.exists():
        raise FileExistsError(out)
    for source, origin in SOURCES.items():
        if sha(sources / f"{source}.zip") != origin["sha256"]:
            raise ValueError(f"Expected the pinned UCI archive for {source}")
    out.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=out.parent) as folder:
        temp, staging = Path(folder), Path(folder) / "result"
        train = read_retail(sources / "retail.zip", temp)
        validation, slice_values = read_visits(sources / "visits.zip", temp)
        files = {}
        with duckdb.connect(config={"threads": "2", "memory_limit": "192MB"}) as db:
            for world in ("retail", "visits", "slice"):
                source = "visits" if world == "slice" else world
                (staging / world).mkdir(parents=True)
                for table, ddl in TABLES[source].items():
                    # Only source-controlled column definitions and predicates, no input SQL.
                    db.execute(f"CREATE OR REPLACE TEMP TABLE raw ({ddl})")
                    db.execute("COPY raw FROM ? (FORMAT CSV, HEADER false)", [str(temp / f"{table}.csv")])
                    where = "WHERE session_id % 3 = 1" if world == "slice" else ""
                    dst = staging / world / f"{table}.parquet"
                    db.execute(f"COPY (SELECT * FROM raw {where}) TO ? (FORMAT PARQUET)", [str(dst)])
                    files[dst.relative_to(staging).as_posix()] = sha(dst)
        manifest = {
            "sources": SOURCES, "files": files, "duckdb": duckdb.__version__, "builder": sha(Path(__file__)),
            "reference": {"retail": train, "visits": validation, "slice": slice_values},
        }
        (staging / "sources.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8", newline="\n",
        )
        anchor = sha(staging / "sources.json")
        checked_data(staging, anchor)
        staging.rename(out)
    return anchor


def checked_data(root: Path, anchor: str) -> dict:
    if sha(root / "sources.json") != anchor:
        raise ValueError("Source manifest digest differs")
    info = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    expected = {f"{world}/{table}.parquet" for world, source in
                (("retail", "retail"), ("visits", "visits"), ("slice", "visits")) for table in TABLES[source]}
    if info["sources"] != SOURCES or set(info["files"]) != expected:
        raise ValueError("Wrong source or table set")
    for folder in ("retail", "visits", "slice"):
        directory = root / folder
        if directory.is_symlink() or directory.is_junction() or any(
                member.is_symlink() or f"{folder}/{member.name}" not in expected for member in directory.iterdir()):
            raise ValueError("Unexpected source member")
    if any(sha(root / key) != info["files"][key] for key in expected):
        raise ValueError("Public Parquet file changed")
    reference = info["reference"]
    # Verify both joins on the exported data against the original Python pass.
    with duckdb.connect(config={"threads": "2", "memory_limit": "192MB"}) as db:
        invoices = db.execute(
            "SELECT count(*), count(DISTINCT invoice_id), sum(units * price_mills), "
            "sum((price_mills < 0)::INT), count(DISTINCT sku) "
            "FROM read_parquet(?) AS lines JOIN read_parquet(?) AS bills USING (invoice_id)",
            [str(root / "retail/line_items.parquet"), str(root / "retail/invoices.parquet")],
        ).fetchone()
        fields = ("lines", "bills", "net_value", "negative_price", "lines_skus")
        if invoices != tuple(reference["retail"][key] for key in fields):
            raise ValueError("Retail Parquet reconciliation failed")
        for world in ("visits", "slice"):
            visits = db.execute(
                "SELECT count(*), sum(purchased::INT), sum(product_pages) "
                "FROM read_parquet(?) AS visits JOIN read_parquet(?) AS pages USING (session_id)",
                [str(root / world / "sessions.parquet"), str(root / world / "engagement.parquet")],
            ).fetchone()
            if visits != tuple(reference[world][key] for key in ("sessions", "converted", "product_views")):
                raise ValueError(f"Session Parquet reconciliation failed for {world}")
    return reference


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    params = parser.parse_args()
    print("sources_sha256", materialize(params.sources, params.out))
