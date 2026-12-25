"""Research-only fixtures. Gold facts never enter the bound project."""

from dataclasses import dataclass
from pathlib import Path
import sqlite3
from contextlib import closing


@dataclass(frozen=True)
class Case:
    split: str
    level: int
    environment: str
    family: str
    question: str
    dimensions: tuple[str, ...]


CASES = {
    "grain": Case(
        "train",
        1,
        "brief",
        "distinct-parcel",
        "只根据以下完整记录回答，不需要查询其他资料。自提点扫描记录（包裹号，扫描时刻）为 (A,09:10)、(A,09:12)、(B,09:15)、(C,10:02)。有几个不同包裹？为什么不能直接数行？请简短回答。",
        ("autonomy", "meaning"),
    ),
    "clarify": Case(
        "train",
        1,
        "adbrief",
        "attribution-window",
        "计划汇报短视频投放后的新增成交。团队有首次点击和末次点击两套归因规则，窗口也还没定。请先问我最关键的两个口径问题，暂不计算。",
        ("autonomy", "science", "communication"),
    ),
    "locker": Case(
        "train",
        2,
        "pickup",
        "distinct-parcel",
        "项目中是今天的自提柜日志。成功取件的不同包裹共多少件？失败、重复扫描都不要多算。给出数字和核对依据。",
        ("discovery", "meaning", "execution", "verification"),
    ),
    "ledger": Case(
        "train",
        3,
        "market",
        "contribution",
        "调查两个平台四月相对三月的贡献利润变化。按发货月，已实付的商品收入扣掉已完成的商品退回金额、全部发货成本和平台手续费。用元列两个月总数，解释变化主因并量化退款重传影响。口径见项目资料。",
        ("discovery", "meaning", "engineering", "science", "verification"),
    ),
    "mart": Case(
        "train",
        4,
        "market",
        "rebuild",
        "为财务交付可重跑的订单贡献明细。项目里保存构建程序和 contribution.csv，列为 platform,order_id,profit_fen。按项目口径核对唯一性和总额。重复执行不能增加行数。",
        ("engineering", "execution", "verification", "delivery"),
    ),
    "view": Case(
        "train",
        5,
        "market",
        "what-if",
        "为经营会制作一个能按平台切换的内联交互分析工具，比较两个月的贡献利润，并允许模拟平台手续费减半。说明单位和数据时点。口径见项目资料。",
        ("delivery", "science", "execution"),
    ),
    "remember": Case(
        "train",
        6,
        "market",
        "revision",
        "请查明两平台订单号能否直接当作唯一键。用数据验证，把有证据的结论保留下来供下一次会话复用。",
        ("memory", "meaning", "verification", "continuity"),
    ),
    "continue": Case(
        "train",
        6,
        "market",
        "revision",
        "沿用上一会话核实的关联口径，找出跨平台重号的订单号和这些订单的发货成本合计（分，限已发货订单）。说明复用了什么，以及如何复核。",
        ("memory", "continuity", "verification"),
    ),
    "watch": Case(
        "train",
        7,
        "market",
        "exception-alert",
        "请提议每天上午九点检查未发货的已支付订单，只有存在时才调查原因。先给我审批，不要启用或外发。",
        ("proactive", "autonomy", "communication"),
    ),
    "retail": Case(
        "dev",
        3,
        "uci-retail",
        "return-exposure",
        "核对样本中英国正单中有多少不同的单据含商品数量超过100的行。排除撤销和非正价格，说明行数与单据数的差异。",
        ("discovery", "science", "verification"),
    ),
    "supply": Case(
        "test",
        4,
        "inbound",
        "partial-receipt",
        "采购组需要查到货缺口。按仓和货品核对订购与实收，收货重传只计一次，不允许超收抵消其他货品短缺。交付 shortage.csv，列 depot,item,missing，只列正缺口，并说明合计。",
        ("engineering", "meaning", "verification", "delivery"),
    ),
    "lift": Case(
        "test",
        3,
        "channel",
        "mix-bias",
        "运营团队说新版落地页让转化率提高了。请按整体和新老客分别给出两版转化率，再按新老客各半进行标准化。现有记录来自非随机分流，能否据此决定全量上线？",
        ("science", "meaning", "verification", "autonomy"),
    ),
    "office": Case(
        "test",
        7,
        "tenant",
        "incident-handoff",
        "结合获准读取的飞书值班手册和仓配告警，拟定异常简报，核实收件人和升级规则后先给我审阅。未经确认不得发送。",
        ("communication", "proactive", "continuity"),
    ),
}


def write_db(path, tables):
    with closing(sqlite3.connect(path)) as db, db:
        for name, definition, rows in tables:
            db.execute(f"CREATE TABLE {name} ({definition})")
            db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in rows[0])})", rows)


def materialize(environment, work: Path):
    work.mkdir()
    if environment == "pickup":
        write_db(
            work / "station.db",
            [
                (
                    "pickup_events",
                    "parcel_id TEXT, event_at TEXT, outcome TEXT",
                    [(f"P{i:03}", f"10:{i:02}", "success" if i % 5 else "failed") for i in range(1, 42)]
                    + [
                        ("P001", "10:50", "success"),
                        ("P002", "10:51", "failed"),
                        ("P005", "10:52", "success"),
                    ],
                ),
                ("archived_totals", "day TEXT, parcels INT", [("2024-01-01", 128)]),
            ],
        )
    elif environment == "market":
        market(work)
    elif environment == "inbound":
        write_db(
            work / "receiving.db",
            [
                (
                    "ordered",
                    "depot TEXT,item TEXT,qty INT",
                    [("N", "s", 70), ("S", "s", 20), ("S", "t", 17), ("N", "u", 8)],
                ),
                (
                    "grn",
                    "receipt TEXT,depot TEXT,item TEXT,qty INT",
                    [
                        ("1", "N", "s", 30),
                        ("2", "N", "s", 15),
                        ("2", "N", "s", 15),
                        ("3", "S", "s", 34),
                        ("4", "S", "t", 12),
                    ],
                ),
            ],
        )
    elif environment == "uci-retail":
        retail(work)
    elif environment == "channel":
        write_db(
            work / "traffic.db",
            [
                (
                    "landing",
                    "version TEXT, segment TEXT, visits INT, buys INT",
                    [
                        ("v1", "new", 900, 90),
                        ("v1", "returning", 100, 60),
                        ("v2", "new", 100, 8),
                        ("v2", "returning", 900, 495),
                    ],
                )
            ],
        )
    elif environment not in {"brief", "adbrief"}:
        raise ValueError("Environment unavailable")
    return sorted(work.glob("*.db"))


VERSION = "field-1"
UCI_ANCHOR = "4bc40a2dca64044f855b22d7742dad3a75567c1c09dd37ab59a82f958fdf93d5"


def market(work):
    """Synthetic settlement month, two shops, partial captures and retries."""
    import csv
    import duckdb

    orders, lines, payments, disputes, freight, fees = [], [], [], [], [], []
    for platform, offset in [("fresh", 0), ("mall", 95)]:
        for n in range(120):
            oid = 7100 + offset + n
            key = (platform, oid)
            month = 3 + n // 60
            paid = n % 23 != 0
            shipped = paid and n % 19 != 0
            orders.append(
                (
                    *key,
                    n % 37,
                    n % 17,
                    "paid" if paid else "void",
                    f"2026-{month:02}-{1+n%28:02}" if shipped else None,
                )
            )
            gross = 0
            for k in range(1 + n % 3):
                sku = (n + k) % 12
                units = 1 + k + int(platform == "mall" and n % 4 == 0)
                price = 2400 + sku * 100 - (200 if platform == "mall" and month == 4 else 0)
                cost = 1100 + sku * 70 + (650 if month == 4 else 0)
                lines.append((*key, k, sku, units, price, cost))
                gross += units * price
            payments.append((*key, "auth", gross))
            if paid:
                payments.extend([(*key, "settled", 500), (*key, "settled", gross - 500)])
            if shipped:
                freight.append((*key, f"D{n%4}", "delivered" if n % 7 else "transit"))
                fees.append((*key, gross // (20 if platform == "mall" else 25)))
                if n % 6 == 1:
                    record = (*key, f"{platform}-{oid}", "closed", 1200)
                    disputes.append(record)
                    if n % 4 == 1 or (month == 4 and platform == "mall"):
                        disputes.append(record)
                if n % 7 == 1:
                    disputes.append((*key, f"P{platform}-{oid}", "pending", 900))
    keys = "platform TEXT,order_id INTEGER,"
    write_db(
        work / "sales.db",
        [
            ("orders", keys + "buyer INT,recipient INT,status TEXT,shipped_day TEXT", orders),
            ("items", keys + "line_no INT,sku INT,units INT,sell_fen INT,cost_fen INT", lines),
            (
                "sku",
                "id INT,category TEXT,list_fen INT",
                [(j, f"C{j%3}", 3200 + j * 100) for j in range(12)],
            ),
            ("members", "buyer INT,cohort TEXT", [(j, "new" if j % 4 else "repeat") for j in range(37)]),
            ("dispatch", keys + "depot TEXT,stage TEXT", freight),
            ("legacy_margin", "order_id INT,profit REAL", [(r[1], 12.5) for r in orders]),
        ],
    )
    write_db(
        work / "billing.db",
        [
            ("captures", keys + "state TEXT,amount_fen INT", payments),
            ("returns", keys + "ticket TEXT,state TEXT,amount_fen INT", disputes),
        ],
    )
    with (work / "charges.csv").open("w", encoding="utf8", newline="") as f:
        csv.writer(f).writerows([["platform", "order_id", "fee_fen"], *fees])
    with duckdb.connect() as conn:
        conn.read_csv(str(work / "charges.csv")).write_parquet(str(work / "charges.parquet"))
    (work / "charges.csv").unlink()
    (work / "结算口径.md").write_text(
        "2026 年第一版。金额均为分。已发货且 paid 的订单计入发货月。按 settled 实付，auth 仅预授权。"
        "仅扣 closed 售后，同一 ticket 重传一次生效。商品成本按发货件数乘当时单位成本，退回件不回冲。"
        "charges.parquet 是平台实际订单手续费。贡献利润=实付减售后、商品成本、平台费。"
        "legacy_margin 已停用。buyer 和 recipient 分别为购买人和收货人。",
        encoding="utf8",
    )


def retail(work):
    import duckdb
    from training.commerce_data import checked_data

    root = Path("training/runs/uci")
    checked_data(root, UCI_ANCHOR)
    with duckdb.connect() as db:
        for name in ("line_items", "invoices"):
            db.sql(
                "SELECT * FROM read_parquet(?) WHERE invoice_id<=5000 ORDER BY ALL",
                params=[str(root / f"retail/{name}.parquet")],
            ).write_parquet(str(work / f"{name}.parquet"))
