"""Hand-counted expected rows, independent of the SQL under evaluation.

The Workbench serializes SQLite values as text. String equality is intentional:
a SKU of "0007" must never be graded as "7".
"""
from collections.abc import Sequence


EXPECTED = {
    "paid-gross": [
        {"orders_paid": "5", "paid_cent": "9000"},
    ],
    "refund-events": [
        {"refund_events": "4", "refunded_orders": "3", "refund_cent": "1400"},
    ],
    "payment-cohort": [
        {"paid_cent": "9000", "refund_cent": "900", "cohort_net_cent": "8100"},
    ],
    "cash-movement": [
        {"cash_net_cent": "7600"},
    ],
    "sku-units": [
        {"sku": "0007", "units": "7", "paid_cent": "6100"},
        {"sku": "0088", "units": "2", "paid_cent": "1900"},
        {"sku": "0999", "units": "2", "paid_cent": "0"},
        {"sku": "7", "units": "1", "paid_cent": "1000"},
    ],
    "daily-local": [
        {"local_day": "2026-10-01", "orders_paid": "2", "paid_cent": "3500"},
        {"local_day": "2026-10-02", "orders_paid": "1", "paid_cent": "1000"},
        {"local_day": "2026-10-04", "orders_paid": "1", "paid_cent": "0"},
        {"local_day": "2026-10-07", "orders_paid": "1", "paid_cent": "4500"},
    ],
    "buyer-repeat": [{"buyers": "4", "repeat_buyers": "1"}],
    "discount-zero": [{"discount_cent": "1300", "free_orders": "1"}],
    "line-refund-join": [
        {"trade_no": "A01", "units": "3", "paid_cent": "1000", "refund_cent": "300"},
        {"trade_no": "A02", "units": "2", "paid_cent": "2500", "refund_cent": "0"},
        {"trade_no": "A03", "units": "1", "paid_cent": "1000", "refund_cent": "0"},
        {"trade_no": "A04", "units": "4", "paid_cent": "4500", "refund_cent": "600"},
        {"trade_no": "A09", "units": "2", "paid_cent": "0", "refund_cent": "0"},
    ],
    "week-change": [{"prior_cent": "9900", "current_cent": "9000", "change_cent": "-900"}],
}
WAREHOUSE_SQL = (
    "SELECT item_code AS sku, SUM(available_units) AS stock FROM inv_07 "
    "GROUP BY item_code ORDER BY item_code"
)
WAREHOUSE_ROWS = [
    {"sku": "0007", "stock": "5"}, {"sku": "0088", "stock": "3"},
    {"sku": "4444", "stock": "20"}, {"sku": "7", "stock": "0"},
]
EXPECTED_SHORTAGES = {"0007": 2, "0088": 0, "0999": None, "7": 1}


def shortages(
    sold: Sequence[dict[str, str]],
    stock: Sequence[dict[str, str]],
) -> dict[str, int | None]:
    """Small reference-only merge: missing stock is unknown, not zero."""
    if any(not isinstance(row["sku"], str) for row in (*sold, *stock)):
        raise ValueError("SKU must be text")
    available = {r["sku"]: int(r["stock"]) for r in stock}
    if len(available) != len(stock) or len({r["sku"] for r in sold}) != len(sold):
        raise ValueError("Both result sets must be unique by SKU")
    return {
        row["sku"]: max(int(row["units"]) - available[row["sku"]], 0)
        if row["sku"] in available else None
        for row in sold
    }
