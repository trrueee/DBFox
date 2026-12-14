"""Reference arithmetic on source rows, independent of all DuckDB transforms."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone


def _date(utc: str) -> date:
    return datetime.fromisoformat(utc).astimezone(timezone(timedelta(hours=8))).date()


def reference(raw: dict[str, list[tuple]], start: date, end: date) -> dict[str, list[tuple]]:
    daily = {start + timedelta(days=i): [0, 0, 0, 0] for i in range((end - start).days)}
    paid, cohort = {}, set()
    for trade, _, ccy, state, _, paid_at, _, amount in raw["t_trade_01"]:
        if ccy != "CNY" or state != "paid":
            continue
        day = _date(paid_at)
        paid[trade] = day
        if day in daily:
            cohort.add(trade)
            daily[day][0] += 1
            daily[day][1] += amount
    for _, trade, state, returned, amount in raw["t_reverse_03"]:
        if trade not in paid or state != "success":
            continue
        actual = _date(returned)
        if trade in cohort and actual < end:
            daily[paid[trade]][2] += amount
        if actual in daily:
            daily[actual][3] += amount

    demand: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for _, trade, sku, units, amount in raw["t_basket_12"]:
        if trade in cohort:
            demand[sku][0] += units
            demand[sku][1] += amount
    stock: dict[str, int] = defaultdict(int)
    for sku, _, quantity in raw["inv_07"]:
        stock[sku] += quantity
    return {
        "mart_day": [
            (day.isoformat(), n, amount, refund, amount - refund, outgoing, amount - outgoing)
            for day, (n, amount, refund, outgoing) in daily.items()
        ],
        "mart_stock": [
            (sku, n, gross, stock.get(sku), max(0, n - stock[sku]) if sku in stock else None)
            for sku, (n, gross) in sorted(demand.items())
        ],
    }
