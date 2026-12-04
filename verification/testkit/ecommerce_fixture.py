"""Synthetic business inputs and signed package fixtures, never production trust."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3

from cryptography.hazmat.primitives.asymmetric import ed25519
from openpyxl import Workbook

from engine.dlc.package_builder import build_dlc_package_from_source

SOURCE_ROOT = Path(__file__).resolve().parents[2] / "dlcs" / "dbfox.ecommerce"


def build_ecommerce_package(output_dir: Path):
    output_dir.mkdir(parents=True, exist_ok=True)
    key = ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(
        b"DBFox ecommerce conformance fixture only; never use for production signing").digest())
    built = build_dlc_package_from_source(SOURCE_ROOT, private_key=key)
    path = output_dir / "dbfox.ecommerce.dbfox-dlc"
    path.write_bytes(built.archive_bytes)
    return path, built


def seed_business_inputs(directory: Path) -> tuple[Path, Path]:
    database = directory / "orders.sqlite3"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE orders (id INTEGER PRIMARY KEY, sku TEXT NOT NULL, net_cents INTEGER, paid_at TEXT, status TEXT);
            INSERT INTO orders VALUES
                (1, '0001', 10, '2026-10-01', 'paid'),
                (2, '0001', 20, '2026-10-31', 'paid'),
                (3, '0002', 8010, '2026-10-15', 'paid'),
                (4, '0002', 900000, '2026-11-01', 'paid'),
                (5, '0001', 900000, '2026-10-15', 'cancelled');
        """)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "销售目标"
    sheet.append(["dimension", "amount", "currency", "period_start", "period_end_exclusive"])
    sheet.append(["0001", "100.00", "CNY", "2026-10-01", "2026-11-01"])
    sheet.append(["0002", "100.00", "CNY", "2026-10-01", "2026-11-01"])
    path = directory / "sales-targets.xlsx"
    workbook.save(path)
    workbook.close()
    return database, path
