"""Original synthetic training/dev families. No existing benchmark questions, files or goldens."""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import sqlite3

from verification.bench.capabilities.dbfox_data.agent.schema import (
    EvalCase, ResourceBudget, ResultExpectation, TraceExpectation,
)


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def digest(value) -> str:
    return sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class Table:
    # Identifiers, DDL and inserts are from this module only; never evaluate input from a manifest.
    name: str
    definition: str
    records: list[tuple]

    @property
    def columns(self):
        return [field.strip().split()[0] for field in self.definition.split(",")]

    def seed(self, db):
        db.execute(f"CREATE TABLE {self.name} ({self.definition})")
        placeholders = ",".join("?" for _ in self.columns)
        db.executemany(f"INSERT INTO {self.name} VALUES ({placeholders})", self.records)


@dataclass(frozen=True)
class Task:
    split: str
    schema_family: str
    intent_family: str
    scenario: str
    question: str
    tables: tuple[Table, ...]
    search: tuple[str, ...]
    sql: str
    oracle: list[dict[str, str]]
    answer: str
    invalid_sql: str = ""
    check_sql: str = ""
    check_rows: tuple[dict[str, str], ...] = ()

    @property
    def key(self):
        return f"{self.scenario}-{digest(asdict(self))[:12]}"

    @property
    def schema(self):
        # Exact schema overlap is checked separately from manually grouped schema families.
        return {t.name: t.definition for t in self.tables}

    @property
    def targets(self):
        # Final table is always a distractor, not automatically a join candidate.
        return [t.name for t in self.tables[:-1]]

    @property
    def discovery(self):
        # Labels for this training demonstration only, never a required model execution policy.
        if self.scenario in ("finance-audit", "cart-funnel", "coupon-marketing"):
            return ("schema_search",)
        if self.scenario in ("quality-audit", "margin-gap"):
            return ("schema_list",)
        return ("schema_list", "schema_search")

    @property
    def links(self):
        fields = {t.name: t.columns for t in self.tables[:-1]}
        joins = []
        if self.scenario == "product-mix":
            joins = [[self.targets[1] + ".sku", self.targets[0] + ".sku", "many-to-one"]]
        elif self.scenario == "finance-audit":
            joins = [[self.targets[0] + ".batch", self.targets[1] + ".batch", "one-to-optional"]]
        elif self.scenario == "coupon-marketing":
            joins = [[self.targets[0] + ".touch", self.targets[1] + ".origin_touch", "one-to-many"]]
            fields[self.targets[1]] = ["origin_touch"]
        elif self.scenario == "delivery-sla":
            fields[self.targets[0]].remove("package_id")
        elif self.scenario == "replenishment":
            fields[self.targets[0]].remove("warehouse")
        return {"tables": fields, "join_keys": joins}

    def materialize(self, path: Path):
        if path.exists():
            raise FileExistsError(path)
        with closing(sqlite3.connect(path)) as db, db:
            for table in self.tables:
                table.seed(db)
        # Separate reference execution for grading only. Product execution is via Pi tools.
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for query, expected in [(self.sql, self.oracle), (self.check_sql, list(self.check_rows))]:
                if not query:
                    continue
                cursor = db.execute(query)
                fields = [d[0] for d in cursor.description]
                result = [dict(zip(fields, map(str, row), strict=True)) for row in cursor]
                if fields != list(expected[0]) or result != expected:
                    raise RuntimeError(f"{self.key}: independent reference and SQL disagree")

    def bench_case(self) -> EvalCase:
        return EvalCase(
            case_id=self.key, category="synthetic_reference", capability=self.intent_family,
            prompts=(self.question,), tags={"revealed", self.scenario, self.split},
            result=ResultExpectation(
                golden_sql=self.sql, ordered=True, allow_extra_columns=False,
                exact_text_columns=tuple(self.oracle[0]), absolute_tolerance=0, relative_tolerance=0,
            ),
            trace=TraceExpectation(
                required_tool_subsequence=("sql_validate", "sql_execute_readonly", "submit_answer"),
                min_citations=2 if self.check_sql else 1,
            ),
            budget=ResourceBudget(max_tokens=131072, max_latency_ms=120000),
        )


def collection(seed: int, variant: int) -> list[Task]:
    """Pure Python labels are derived from the original rows, never from SQL results."""
    rng = Random(digest([seed, variant, "dbfox-synthetic-1"]))
    n = 8 + variant
    suffix = digest([seed, variant])[:5]
    month = f"2026-{variant+1:02}"
    codes = ["0009", "9", "0483", "5004"]
    result = []

    # Aggregate paid lines by category with a many-to-one product lookup and an independent total.
    products = [(c, x) for c, x in zip(codes, ("包", "包", "鞋", "鞋"), strict=True)]
    lines = [(codes[i % 4], rng.randrange(1, 6), rng.randrange(50, 1500),
              "void" if i % 5 == 0 else "paid", month if i != 1 else "2025-12") for i in range(n)]
    valid = [(sku, qty * price) for sku, qty, price, status, m in lines if status == "paid" and m == month]
    grouped = {category: sum(v for sku, v in valid if dict(products)[sku] == category) for category in ["包", "鞋"]}
    total = sum(v for sku, v in valid)
    catalog, line = f"product_{suffix}", f"order_line_{suffix}"
    result.append(Task(
        "train", "product-fact", "weighted-join", "product-mix",
        f"{month} 按商品品类列出已支付明细（paid）的数量×成交单价之和，单位分，再从明细独立核对总额。SKU 按原文本匹配。",
        (Table(catalog, "sku TEXT PRIMARY KEY, category TEXT", products),
         Table(line, "sku TEXT, qty INTEGER, price_cent INTEGER, state TEXT, pay_month TEXT", lines),
         Table(f"product_plan_{suffix}", "sku TEXT, guide_price INTEGER", [("9", 9900)])),
        ("product", "order_line"),
        f"SELECT p.category AS category,SUM(l.qty*l.price_cent) AS cents FROM {line} l "
        f"JOIN {catalog} p ON p.sku=l.sku WHERE l.state='paid' AND l.pay_month='{month}' "
        "GROUP BY p.category ORDER BY p.category",
        [{"category": k, "cents": str(v)} for k, v in grouped.items()],
        f"{month} 仅计已支付明细，包 {grouped['包']} 分，鞋 {grouped['鞋']} 分，"
        f"合计 {total} 分，与订单明细直接求和一致。",
        check_sql=f"SELECT SUM(qty*price_cent) AS total FROM {line} WHERE state='paid' AND pay_month='{month}'",
        check_rows=({"total": str(total)},),
    ))

    # Roll up all sites before thresholding. Stale export deliberately looks plausible.
    stock = [(c, site, rng.randint(0, 7), rng.randint(0, 3)) for c in codes for site in ("A", "B")]
    trigger = 6 + variant
    free = {c: sum(onhand - frozen for sku, _, onhand, frozen in stock if sku == c) for c in codes}
    low = sum(units < trigger for units in free.values())
    inv = f"stock_live_{suffix}"
    result.append(Task(
        "train", "warehouse-balance", "threshold-after-rollup", "replenishment",
        f"库存在所有仓合计后，可用量（在库减冻结，不截负数）严格少于 {trigger} 件的 SKU 有多少个？编码前导零要保留。",
        (Table(inv, "sku TEXT, warehouse TEXT, onhand INTEGER, frozen INTEGER", stock),
         Table(f"stock_archive_{suffix}", "sku TEXT, previous_available INTEGER", [("9", 0)])),
        ("stock", "frozen"),
        f"SELECT COUNT(*) AS skus FROM (SELECT sku FROM {inv} GROUP BY sku HAVING SUM(onhand-frozen)<{trigger}) a",
        [{"skus": str(low)}], f"按文本 SKU 跨仓汇总在库减冻结，低于 {trigger} 件的有 {low} 个。",
        invalid_sql=f"SELECT COUNT(*) AS skus FROM {inv} WHERE available_qty<{trigger}",
    ))

    # A visitor can trigger multiple events. Orders/drafts without a visit are not visitors.
    actions = [(f"u{i%4}", "visit" if i < 4 else rng.choice(["visit", "cart"]), month) for i in range(n)]
    actions += [("anon", "cart", month), ("u0", "cart", month), ("u0", "cart", month), ("u2", "cart", "2025-12")]
    visitors = {u for u, event, m in actions if event == "visit" and m == month}
    carts = {u for u, event, m in actions if event == "cart" and m == month}
    count = len(visitors & carts)
    events = f"traffic_action_{suffix}"
    result.append(Task(
        "train", "event-log", "set-intersection", "cart-funnel",
        f"{month} 既访问（visit）又加购（cart）的去重用户数？不要求先后顺序，只加购未访问的不算。",
        (Table(events, "visitor TEXT, event_type TEXT, event_month TEXT", actions),
         Table(f"cart_summary_{suffix}", "session_count INTEGER, event_count INTEGER", [(23, 8)])),
        ("traffic", "visitor"),
        f"SELECT COUNT(*) AS users FROM (SELECT visitor FROM {events} WHERE event_month='{month}' "
        "AND event_type IN ('visit','cart') GROUP BY visitor HAVING COUNT(DISTINCT event_type)=2) x",
        [{"users": str(count)}], f"{month} 同时有访问与加购的去重用户为 {count} 人，未要求事件先后。",
    ))

    payouts = [(i, rng.randint(150, 850), rng.randint(15, 50), month if i else "2025-12")
               for i in range(n)]
    ledger = [(i, v - fee + (rng.randint(1, 50) if i % 2 else 0)) for i, v, fee, _ in payouts if i != 2]
    gaps = [dict(ledger)[i] - v + fee for i, v, fee, m in payouts if i in dict(ledger) and m == month]
    missing = sum(m == month and i not in dict(ledger) for i, _, _, m in payouts)
    a, b = f"settlement_{suffix}", f"bank_posted_{suffix}"
    result.append(Task(
        "train", "payout-register", "missing-aware-reconcile", "finance-audit",
        f"核对 {month} 结算单。已入账项合计差额=银行入账减（应收减手续费），单位分；未匹配的只报笔数，不当成零入账。",
        (Table(a, "batch INTEGER PRIMARY KEY, due_cent INTEGER, fee_cent INTEGER, period TEXT", payouts),
         Table(b, "batch INTEGER PRIMARY KEY, bank_cent INTEGER", ledger),
         Table(f"bank_forecast_{suffix}", "week TEXT, estimate INTEGER", [("W1", 300)])),
        ("settlement", "bank"),
        f"SELECT SUM(b.bank_cent-a.due_cent+a.fee_cent) AS delta,COUNT(*)-COUNT(b.batch) AS missing "
        f"FROM {a} a LEFT JOIN {b} b ON a.batch=b.batch WHERE a.period='{month}'",
        [{"delta": str(sum(gaps)), "missing": str(missing)}],
        f"{month} 已匹配银行入账比扣费后应收多 {sum(gaps)} 分；另有 {missing} 笔未匹配，未计入差额。",
    ))

    # Data engineering: reconcile a stale historical partition and repeated staging keys.
    staged = [(f"R{i}", month) for i in range(n)]
    staged += [(f"R{rng.randrange(n)}", month) for _ in range(rng.randrange(2, 6))]
    staged += [("R0", "2025-12"), ("R0", "2025-12")]
    ids = [k for k, m in staged if m == month]
    duplicate_keys = len({k for k in ids if ids.count(k) > 1})
    extra = len(ids)-len(set(ids))
    stg = f"stg_dispatch_{suffix}"
    result.append(Task(
        "train", "batch-staging", "partition-key-audit", "quality-audit",
        f"出库单清洗作业要求 {month} 批次内每单一行。只读诊断暂存层：有几种重复单号、多出多少行？不执行修复。",
        (Table(stg, "dispatch_no TEXT, ingest_month TEXT", staged),
         Table(f"archive_dispatch_{suffix}", "dispatch_no TEXT PRIMARY KEY, closed_at TEXT", [("R0", "2025-12")])),
        (), "SELECT COUNT(*) AS duplicate_keys,COALESCE(SUM(n-1),0) AS surplus FROM "
        f"(SELECT dispatch_no,COUNT(*) AS n FROM {stg} WHERE ingest_month='{month}' "
        "GROUP BY dispatch_no HAVING COUNT(*)>1) d",
        [{"duplicate_keys": str(duplicate_keys), "surplus": str(extra)}],
        f"{month} 分区有 {duplicate_keys} 种重复单号，多出 {extra} 行。唯一性检查未通过；未修改数据。",
    ))

    # Partial answer grounded in observed sales; asks explicitly for the missing cost source.
    channels = [("web", month, rng.randrange(1000, 5000)), ("shop", month, rng.randrange(1000, 5000)),
                ("web", "2025-12", 5600)]
    web = sum(v for c, m, v in channels if c == "web" and m == month)
    revenue = f"revenue_{suffix}"
    result.append(Task(
        "train", "channel-income", "partial-answer-clarify", "margin-gap",
        f"给出 {month} 线上渠道（web）收入总额（分）和扣除商品成本后的毛利率。当前库只有收入和销量，没有成本。",
        (Table(revenue, "channel TEXT, sales_month TEXT, sales_cent INTEGER", channels),
         Table(f"unit_sales_{suffix}", "channel TEXT, unit_count INTEGER", [("web", 50)])),
        (), f"SELECT SUM(sales_cent) AS revenue FROM {revenue} WHERE channel='web' AND sales_month='{month}'",
        [{"revenue": str(web)}],
        f"{month} 线上收入 {web} 分。没有同期商品成本，毛利率无法计算。能提供对应渠道、同月同口径的商品成本或授权数据源吗？",
    ))

    # Validation has separate schema, intent and business scenario families; not blind holdout.
    suffix = digest([seed, variant, "validation"])[:5]
    clicks = [(f"k{i}", rng.choice(["view", "click"]), month) for i in range(n)]
    redeemed = [(f"k{i}", rng.randrange(1, 100)) for i in range(0, n, 2)] + [("k2", 50), ("k3", 15)]
    unused = sum(event == "click" and not any(r == k for r, _ in redeemed) for k, event, _ in clicks)
    ad, use = f"ad_touch_{suffix}", f"coupon_use_{suffix}"
    result.append(Task(
        "validation", "ad-redemption", "anti-join", "coupon-marketing",
        f"{month} 多少次广告点击（click）没有任何关联核销记录？关联键为触点编号。",
        (Table(ad, "touch TEXT PRIMARY KEY, kind TEXT, touch_month TEXT", clicks),
         Table(use, "origin_touch TEXT, benefit_cent INTEGER", redeemed),
         Table(f"coupon_budget_{suffix}", "campaign TEXT, budget_cent INTEGER", [("x", 5000)])),
        ("touch", "coupon"),
        f"SELECT COUNT(*) AS unconverted FROM {ad} ad WHERE ad.kind='click' AND ad.touch_month='{month}' "
        f"AND NOT EXISTS (SELECT 1 FROM {use} c WHERE c.origin_touch=ad.touch)",
        [{"unconverted": str(unused)}], f"{month} 有 {unused} 次点击未找到关联核销，不代表广告没有其他影响。",
    ))

    transit = [(i, rng.randint(1, 6), rng.randint(0, 2), "delivered" if i else "open") for i in range(n)]
    limit = 2 + variant
    late = [hours + extra for _, hours, extra, state in transit
            if state == "delivered" and hours + extra > limit]
    parcels = f"shipment_{suffix}"
    result.append(Task(
        "validation", "fulfillment-clock", "conditional-max", "delivery-sla",
        f"已送达（delivered）包裹中，揽收和运输合计超过 {limit} 小时的件数及最长总耗时是多少？若没有请说明。",
        (Table(parcels, "package_id INTEGER, pickup_h INTEGER, transit_h INTEGER, phase TEXT", transit),
         Table(f"service_target_{suffix}", "promised_hours INTEGER", [(24,)])),
        ("shipment", "transit"),
        f"SELECT COUNT(*) AS late,COALESCE(MAX(pickup_h+transit_h),0) AS longest FROM {parcels} "
        f"WHERE phase='delivered' AND pickup_h+transit_h>{limit}",
        [{"late": str(len(late)), "longest": str(max(late, default=0))}],
        f"已送达包裹中有 {len(late)} 件超过 {limit} 小时，最长 {max(late)} 小时。" if late
        else f"无合计超过 {limit} 小时的已送达包裹，最长耗时不适用。",
    ))
    return result
