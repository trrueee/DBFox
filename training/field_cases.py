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
    "propensity": Case(
        "test",
        4,
        "uci-blind",
        "purchase-probability",
        "网站想在会话开始时预估购买概率。用历史样本拟合合适的概率模型，给待评会话逐条打分，交付 scores.csv（session_id,probability）和可复用程序。请说明如何防止泄漏、如何与常数基线比较及上线局限。session_id 仅用于对齐，不是预测特征。评价使用 Brier 分数。",
        ("science", "engineering", "verification", "delivery"),
    ),
    "edit": Case(
        "train",
        6,
        "pricing",
        "price-app",
        "这是上次交付的定价应用。给渠道团队继续使用，请保留原有滑块、利润、回本价和复位，增加渠道切换：直营不抽佣、平台仍抽10%，默认平台。复位要同时恢复售价和渠道。交付可直接操作的内联应用。原交付如下：",
        ("delivery", "continuity"),
    ),
    "calendar": Case(
        "dev",
        5,
        "uk-daily",
        "day-browser",
        "经营会需要可操作的内联日销量数据应用。输入2011年月号后，绑定销售数据库动态查询对应月份销量最高的5个有记录日，按销量降序、并列日期升序。界面默认11月，显示日期和销量，可切换月份重查。",
        ("delivery", "execution"),
    ),
    "cash": Case(
        "train",
        3,
        "clearing",
        "settlement-gap",
        "月末核对到账差异。按结算批次给出应到账、实到账和差额（元），区分能由规则变更解释的金额和仍需平台查证的金额。规则与流水在项目里。",
        ("meaning", "verification", "science"),
    ),
    "hold": Case(
        "train",
        2,
        "clearing",
        "refund-exposure",
        "业务说把审核中的退款也提前计入，否则现金预测太乐观。请量化按批次还可能多退多少钱，说明为什么不能把它直接列为已退，以及能否把这笔风险当作到账差额的原因。",
        ("meaning", "verification", "autonomy"),
    ),
    "handoff": Case(
        "train",
        6,
        "depot",
        "warehouse-pick",
        "盘点前核实各仓箱单到库存SKU的关联键和单位，业务将库存系统SKU称为内部货号。请验证是否一对一，并把可靠发现留给下次会话。",
        ("memory", "meaning", "verification"),
    ),
    "pick": Case(
        "train",
        6,
        "depot",
        "warehouse-pick",
        "按项目已有资料，为仓库生成明天的拣货表。按仓和内部货号汇总需要拣出的件数、当前能拣的件数与剩余库存。给出合计，缺货时最多拣出现有量。",
        ("memory", "meaning", "verification"),
    ),
    "price": Case(
        "train",
        5,
        "pricing",
        "price-app",
        "做一个对话内可运行的 JavaScript 定价小应用，给商品经理现场试价。每件进价60元，平台抽取售价的10%，另付每件运费6元。用滑块调整售价（50至150元，默认100元），显示单件利润、盈亏平衡售价和盈亏提示，提供复位。金额保留两位小数。",
        ("delivery", "execution"),
    ),
    "forecast": Case(
        "dev",
        4,
        "uk-daily",
        "forecast-holdout",
        "英国门店要为2011年11月最后一周备货。用11月23日及之前的数据，对24日至30日每日销量做预测。以此前一周同星期销量为基准，在最后7天对照真实值给出基准和所选方案的MAE。说明防止未来信息泄漏的办法及决策局限。",
        ("science", "verification", "meaning"),
    ),
    "claims": Case(
        "train",
        4,
        "carrier",
        "freight-audit",
        "核对快递月账单。交付可复用的核账程序和 claims.csv，列 tracking,over_fen，仅列实际多扣费的运单及多扣分数，汇总可申诉总额并说明重传及冲正处理。合同在项目中。",
        ("engineering", "verification", "delivery"),
    ),
    "late": Case(
        "train",
        3,
        "carrier",
        "sla",
        "履约经理想知道两条线路各自的准时率及逾期件数，哪条线路贡献了更多逾期？按合同口径，区分未签收和确实迟到。",
        ("analysis", "verification"),
    ),
    "alarm": Case(
        "train",
        7,
        "depot",
        "onetime-stock",
        "请提议一次性任务，审批后1分钟检查可用库存低于20件的货品。仅在发现时核实涉及哪张明日出库单，算出对应发货需求与缺口，在本会话给我简报。不要修改文件或外发。",
        ("proactive", "meaning", "continuity"),
    ),
    "mapping": Case(
        "train",
        6,
        "depot",
        "pack-identity",
        "仓配换系统后，门店说同一货号的装箱数有时不同。请核实两套编码怎么对应、哪些订单会因错用换算比例出错。后面的同事还会在这个项目里做补货。",
        ("memory", "meaning", "discovery"),
    ),
    "replenish": Case(
        "train",
        6,
        "depot",
        "pack-identity",
        "以当前项目资料核算两仓明天发货还各缺多少件。按仓和内部货号列出正缺口，不能跨货品或仓调剂，并解释换算依据和总缺口。",
        ("meaning", "verification", "engineering"),
    ),
    "dispatch": Case(
        "train",
        3,
        "depot",
        "shortage-triage",
        "承运商只能优先处理一张发货单。哪个单独订单要求的件数最多？请列明仓、单号、货号与件数，用业务口径解释为何不能只按箱数排。",
        ("meaning", "discovery", "verification"),
    ),
    "bins": Case(
        "train",
        5,
        "depot",
        "inventory-ui",
        "仓库主管需要在对话里切换仓库，实时从库存库查询各内部货号可用件数和合计，库存更新后能重新查，不要写死数值。默认东仓。",
        ("delivery", "execution"),
    ),
    "visitors": Case(
        "test",
        3,
        "uci-shoppers",
        "visitor-inference",
        "这批网站访问记录里新客和回访客的购买率相差多少个百分点？给出两组样本量、成交数、差值的近似95%置信区间，并说明能否推断新客政策有效。只比较这两类。",
        ("science", "meaning", "verification"),
    ),
    "sim": Case(
        "train",
        5,
        "freight",
        "shipping-sim",
        "给运营做一个能直接在对话中操作的运费补贴模拟器。每单原贡献12元，日均500单。每单补贴0至10元可调，默认3元，单量提升0至100%可调，默认20%。实时显示补贴后日贡献、相对原方案的增减和回本所需最低提升率。要有直观对比图，方便会上演示。",
        ("delivery", "science"),
    ),
    "revise": Case(
        "train",
        6,
        "freight",
        "shipping-sim",
        "刚才的模拟器还需要给小店用。保留现有功能，把原日单量也改成可调，默认仍为500，增加一键复位，并标明提升率超过100%才回本的情形。请直接给出改好的内联应用。",
        ("delivery", "continuity"),
    ),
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
    elif environment == "clearing":
        write_db(
            work / "settle.db",
            [
                (
                    "orders",
                    "id INTEGER, batch TEXT, paid_fen INTEGER, placed TEXT",
                    [
                        (i, "JUN" if i <= 160 else "JUL", 1800 + 100 * (i % 39), "2026-06-25")
                        for i in range(1, 341)
                    ],
                ),
                (
                    "refund_log",
                    "case_id TEXT, order_id INT, result TEXT, amount_fen INT",
                    [
                        (f"T{i}", i, "done" if i % 4 else "review", 200 + 100 * (i % 5))
                        for i in range(3, 341, 3)
                    ]
                    + [(f"T{i}", i, "review", 200 + 100 * (i % 5)) for i in range(9, 341, 9) if i % 4],
                ),
                ("bank", "batch TEXT, net_fen INTEGER", [("JUN", 0), ("JUL", 0)]),
            ],
        )
        with closing(sqlite3.connect(work / "settle.db")) as db, db:
            for key, bps, gap in [("JUN", 500, 0), ("JUL", 350, 375)]:
                amt = db.execute(
                    """SELECT sum(paid_fen-coalesce(r.amount_fen,0)-
                  cast((paid_fen*?+5000)/10000 AS INT)) FROM orders o LEFT JOIN refund_log r
                  ON o.id=r.order_id AND r.result='done' WHERE batch=?""",
                    (bps, key),
                ).fetchone()[0]
                db.execute("UPDATE bank SET net_fen=? WHERE batch=?", (amt - gap, key))
        (work / "对账约定.md").write_text(
            "金额分。按结算批次收佣，不看下单日。JUN收实付5%，JUL起改3.5%，逐单四舍五入到分。退款不返佣，按售后单扣已完成退款，done覆盖历史review。银行到账已是净额。",
            encoding="utf8",
        )
    elif environment == "carrier":
        import csv, json

        with (work / "waybills.csv").open("w", newline="", encoding="utf8") as f, (
            work / "debits.jsonl"
        ).open("w", encoding="utf8") as log:
            out = csv.writer(f)
            out.writerow(["tracking", "route", "grams", "signed_hours"])
            for i in range(1, 1201):
                route = "R" if i % 3 else "S"
                tracking = f"SF{i:06}"
                out.writerow(
                    [tracking, route, 200 + (i % 21) * 125, "" if i % 41 == 0 else 15 + i % 43]
                )
                fee = (650 if route == "R" else 800) + 175 * max(
                    0, ((200 + (i % 21) * 125) - 1) // 1000
                )

                def entry(key, amount):
                    return json.dumps(dict(event=key, ref=tracking, debit=amount)) + "\n"

                line = entry(f"p{i}", fee + (300 if i % 17 == 0 else 0))
                log.write(line * (2 if i % 29 == 0 else 1))
                if i % 51 == 0:
                    log.write(entry(f"c{i}", -300))
        (work / "合同.md").write_text(
            "金额分。R首公斤650，S首公斤800，超过1公斤部分每开始1公斤加175。账单按event去重，负数为冲正。承诺R在36小时内、S在48小时内签收，含边界，未签收暂不计准时率。",
            encoding="utf8",
        )
    elif environment == "uk-daily":
        from training.commerce_data import checked_data
        import duckdb

        root = Path("training/runs/uci")
        checked_data(root, UCI_ANCHOR)
        with duckdb.connect() as db:
            records = db.execute(
                """SELECT issued_day::varchar,sum(units) FROM read_parquet(?) JOIN read_parquet(?) USING(invoice_id)
            WHERE market='United Kingdom' AND NOT cancelled AND units>0 AND price_mills>0
            AND issued_day < '2011-12-01' GROUP BY 1 ORDER BY 1""",
                [str(root / "retail/line_items.parquet"), str(root / "retail/invoices.parquet")],
            ).fetchall()
        write_db(work / "daily.db", [("sales", "day TEXT,units INTEGER", records)])
        (work / "口径.md").write_text(
            "英国非撤销正价正数量日销量，无记录日按0计，覆盖2010年12月1日至2011年11月30日。",
            encoding="utf8",
        )
    elif environment == "depot":
        write_db(
            work / "stock.db",
            [
                (
                    "balance",
                    "hub TEXT, sku TEXT, available_units INTEGER",
                    [("东", "A", 61), ("东", "B", 90), ("西", "A", 18), ("西", "B", 59)],
                ),
                (
                    "package",
                    "hub TEXT, sku TEXT, vendor_ref TEXT, pieces_per_case INTEGER",
                    [
                        ("东", "A", "17", 12),
                        ("东", "B", "26", 6),
                        ("西", "A", "26", 8),
                        ("西", "B", "17", 24),
                    ],
                ),
            ],
        )
        write_db(
            work / "outbound.db",
            [
                (
                    "loads",
                    "dispatch_no TEXT, depot TEXT, article TEXT, cartons INTEGER",
                    [
                        ("D1", "东", "17", 3),
                        ("D2", "东", "17", 4),
                        ("D3", "西", "17", 4),
                        ("D4", "西", "26", 3),
                        ("D5", "东", "26", 14),
                    ],
                )
            ],
        )
        (work / "交班.md").write_text(
            "出库系统是明日全部待发箱单，每行一单。库存可用量已扣锁定，按件。装箱规格由各仓自行维护。",
            encoding="utf8",
        )
    elif environment == "uci-blind":
        import duckdb
        from training.commerce_data import checked_data

        root = Path("training/runs/uci")
        checked_data(root, UCI_ANCHOR)
        with duckdb.connect() as db:
            data = db.read_parquet(str(root / "visits/sessions.parquet"))
            data.filter("session_id % 5 != 0").order("session_id").write_parquet(
                str(work / "history.parquet")
            )
            data.filter("session_id % 5 = 0").project("* EXCLUDE (purchased)").order(
                "session_id"
            ).write_parquet(str(work / "score.parquet"))
    elif environment == "uci-shoppers":
        from training.commerce_data import checked_data
        import duckdb

        root = Path("training/runs/uci")
        checked_data(root, UCI_ANCHOR)
        with duckdb.connect() as db:
            rows = db.read_parquet(str(root / "visits/sessions.parquet")).fetchall()
        write_db(
            work / "website.db",
            [
                (
                    "sessions",
                    "session_id INT,visit_month TEXT,visitor_type TEXT,weekend INT,traffic_source INT,purchased INT",
                    rows,
                )
            ],
        )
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
    elif environment not in {"brief", "adbrief", "freight", "pricing"}:
        raise ValueError("Environment unavailable")
    return sorted(work.glob("*.db"))


VERSION = "field-1"
PRICE_SOURCE = "4b455300fa67517a0995404165066944ed524b123dd16849bf7930022ef78dc7"
PREVIOUS = {"continue": "remember", "revise": "sim", "replenish": "mapping", "pick": "handoff"}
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
            (
                "members",
                "buyer INT,cohort TEXT",
                [(j, "new" if j % 4 else "repeat") for j in range(37)],
            ),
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
