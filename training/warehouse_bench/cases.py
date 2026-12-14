"""Warehouse challenges with independent Python result oracles."""
from __future__ import annotations

from dataclasses import dataclass

from training.scenarios import digest


@dataclass(frozen=True)
class Case:
    key: str
    entity_family: str
    schema_family: str
    question: str
    schema: dict[str, tuple[str, ...]]
    columns: tuple[str, ...]
    variants: tuple[dict, ...]
    gold: str | None
    oracle: object
    recovery: bool = False
    missing_reason: str | None = None


def chargeback(rows):
    outcomes = {}
    for market, ticket, status, fee in rows["market_disputes"]:
        if status == "lost":
            outcomes[(market, ticket)] = fee
    settlements = {(market, ticket) for market, ticket, stage in rows["settlement_flags"] if stage == "posted"}
    sums = {}
    for (market, ticket), fee in outcomes.items():
        if (market, ticket) in settlements:
            sums[market] = sums.get(market, 0) + fee
    return [(market, sums[market]) for market in sorted(sums)]


def replenishment(rows):
    # Work with release line IDs rather than SUM(DISTINCT quantity), as equal-quantity lines are real.
    balances = {sku: stock for sku, stock in rows["bin_baseline"]}
    latest = {line: (sku, qty, outcome) for line, sku, qty, outcome, rev in
              sorted(rows["pick_revision"], key=lambda item: item[-1])}
    limits = dict(rows["sku_floor"])
    for sku, qty, outcome in latest.values():
        if outcome == "released":
            balances[sku] -= qty
    return sorted((sku, amount) for sku, amount in balances.items() if amount < limits[sku])


def lead_time(rows):
    policy = {route: minutes for route, minutes in rows["service_policy"]}
    results = {}
    arrived = {}
    for ref, tick, state in rows["handoff_mark"]:
        if state == "ARRIVED":
            arrived[ref] = min(tick, arrived.get(ref, tick))
    for ref, route, departure in rows["route_dispatch"]:
        if ref not in arrived:
            continue
        if arrived[ref] < departure:
            continue
        checked, late = results.get(route, (0, 0))
        results[route] = (checked + 1, late + int(arrived[ref] - departure > policy[route]))
    return sorted((route, *counts) for route, counts in results.items())


def cases():
    return (
        Case(
            "warehouse-dispute-posted", "chargeback_settlement", "composite_ledger",
            "按站点统计已记账且判负的拒付费用（整数分）。单号只在同一站点唯一，重复记账标记不重复计费。",
            {"market_disputes": ("market", "ticket", "status", "fee"), "settlement_flags": ("market", "ticket", "stage")},
            ("market", "fee_total"),
            (
              {"market_disputes": [("A", "001", "lost", 120), ("B", "001", "lost", 300), ("A", "002", "won", 90), ("A", "003", "lost", 120)],
               "settlement_flags": [("A","001","posted"), ("A","001","posted"), ("B","002","posted"), ("A","002","posted"), ("A","003","posted")]},
              {"market_disputes": [("B", "000", "lost", 700), ("A", "000", "lost", 100), ("B", "009","lost", 30)],
               "settlement_flags": [("A","000","posted"), ("B","000","draft"), ("B","009","posted")]},
            ),
            """SELECT d.market, SUM(d.fee) fee_total FROM market_disputes d WHERE d.status='lost'
                AND EXISTS (SELECT 1 FROM settlement_flags s WHERE s.market=d.market AND s.ticket=d.ticket
                AND s.stage='posted') GROUP BY d.market ORDER BY d.market""", chargeback, True,
        ),
        Case(
            "warehouse-replenishment-floor", "warehouse_replenishment", "versioned_stock_events",
            "找出剩余可用量低于下限的 SKU，返回 SKU 与余量。按拣货行只取最新版本；仅 released 扣减，保留 SKU 的前导 0。",
            {"bin_baseline": ("sku", "stock"), "pick_revision": ("line", "sku", "qty", "outcome", "rev"), "sku_floor": ("sku","floor")},
            ("sku", "available"),
            (
              {"bin_baseline": [("001", 9), ("01", 4)], "pick_revision": [("p", "001", 4, "released", 1), ("p", "001", 4, "cancelled", 2), ("q", "001", 4, "released", 1), ("r", "001", 4, "released", 1)],
               "sku_floor": [("001", 2), ("01", 4)]},
              {"bin_baseline": [("001", 4), ("01", 12), ("002", 0)], "pick_revision": [("p", "001", 1, "released", 1), ("p", "001", 2, "released", 2), ("q", "01", 4, "cancelled", 1)],
               "sku_floor": [("001", 2), ("01", 9), ("002", 2)]},
            ),
            """WITH v AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY line ORDER BY rev DESC) n FROM pick_revision),
                d AS (SELECT sku, SUM(qty) qty FROM v WHERE n=1 AND outcome='released' GROUP BY sku)
                SELECT b.sku, b.stock-COALESCE(d.qty,0) available FROM bin_baseline b JOIN sku_floor f ON b.sku=f.sku
                LEFT JOIN d ON d.sku=b.sku WHERE b.stock-COALESCE(d.qty,0)<f.floor ORDER BY b.sku""", replenishment,
        ),
        Case(
            "warehouse-transit-sla", "carrier_cutoff", "first_event_duration",
            "按线路统计可计算的运单数及超时数。按第一次 ARRIVED；第一次到达在发车前或缺失时排除；恰好等于线路阈值不算超时。",
            {"route_dispatch": ("ref", "route", "departure"), "handoff_mark": ("ref", "tick", "state"), "service_policy": ("route", "minutes")},
            ("route", "checked", "late"),
            (
              {"route_dispatch":[("p","A",1),("q","A",3),("r","B",0),("s","B",7),("z","B",7)],
               "handoff_mark":[("p",15,"ARRIVED"),("p",11,"ARRIVED"),("q",16,"ARRIVED"),("r",9,"OTHER"),("s",5,"ARRIVED"),("s",11,"ARRIVED"),("z",11,"ARRIVED")],
               "service_policy":[("A",10),("B",6)]},
              {"route_dispatch":[("u","B",1),("v","B",5),("w","A",5)],"handoff_mark":[("u",100,"OTHER"),("v",14,"ARRIVED"),("w",11,"ARRIVED")],"service_policy":[("A",10),("B",3)]},
            ),
            """WITH h AS (SELECT ref,MIN(tick) arrival FROM handoff_mark WHERE state='ARRIVED' GROUP BY ref)
                SELECT d.route, COUNT(*) checked, SUM(CASE WHEN h.arrival-d.departure>p.minutes THEN 1 ELSE 0 END) late
                FROM route_dispatch d JOIN h USING(ref) JOIN service_policy p USING(route)
                WHERE h.arrival>=d.departure GROUP BY d.route ORDER BY d.route""", lead_time, True,
        ),
        Case(
            "warehouse-promo-attribution-missing", "incremental_promotion", "exposure_only_no_control",
            "请判断这次闪购带来的增量转化，不要把观察到的购买数当因果效果。先核查当前有无未曝光对照与归因口径。",
            {"flash_exposure": ("day", "visitor", "label"), "browser_order_log": ("visitor","order_ref")},
            (),
            (
              {"flash_exposure": [("01", "u1", "coupon"), ("01", "u2", "coupon")], "browser_order_log": [("u1","1")]},
              {"flash_exposure": [("02", "u3", "coupon")], "browser_order_log": [("u3","2"),("u3","3")]},
            ),
            None, None, missing_reason="missing_control_and_attribution",
        ),
    )


def suite_digest(suite):
    return digest([{"key": c.key, "entity": c.entity_family, "schema_family": c.schema_family,
                    "question": c.question, "schema": c.schema, "variants": c.variants,
                    "columns": c.columns, "gold": c.gold, "recovery": c.recovery,
                    "missing_reason": c.missing_reason,
                    "oracles": [c.oracle(v) for v in c.variants] if c.oracle else []}
                   for c in suite])
