"""Synthetic outdoor retailer. The event ledger and future demand stay with the reviewer."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import csv
from datetime import date, timedelta
import json
from pathlib import Path
from random import Random
import sqlite3

from openpyxl import Workbook
import pyarrow as pa
import pyarrow.parquet as pq

START = date(2025, 5, 12)
HUBS = ("江北", "南湾", "西岭")
# article, price, landed cost (fen), carton, central stock (cartons), incremental value (fen)
GOODS = (
    ("折叠椅", 13800, 8600, 6, 28, 3900),
    ("防潮垫", 8800, 5900, 12, 22, 1900),
    ("营地灯", 11900, 7200, 8, 30, 3500),
    ("天幕", 23900, 14200, 4, 34, 8050),
    ("保温袋", 9900, 6100, 10, 24, 2500),
    ("推车", 32900, 22900, 3, 36, 8100),
)
FLOW = ((114, 78, 98, 82, 53, 64), (72, 107, 67, 63, 97, 52), (67, 63, 100, 84, 72, 81))
LIFT = (1.12, 1.02, 1.15, 1.25, 1.05, 1.18)
LANES = ((35, 4650), (31, 3950), (32, 5550))
FREIGHT_BUDGET = 402000


def _sku(i):
    return f"Q{i+11}"


def _capacity(work, supply, stock):
    book = Workbook()
    products = book.active
    products.title = "货品"
    products.append(["款号", "品名", "采购成本分", "件每箱", "中心可发箱", "补回贡献分每件", "秋游曝光系数"])
    lanes = book.create_sheet("干线")
    lanes.append(["目的仓", "最多箱", "整箱运价分"])
    for hub, lane in zip(HUBS, LANES):
        lanes.append([hub, *lane])
    for i, (name, _, cost, pack, available, margin) in enumerate(GOODS):
        sku = _sku(i)
        products.append([sku, name, cost, pack, available, margin, LIFT[i]])
        for h, hub in enumerate(HUBS):
            # Two historic counts plus the late release of a quality hold.
            free = round(FLOW[h][i] * ((1.25, 2.9, 1.85, 1.14, 3.1, 1.32)[(i + 2*h) % 6]))
            reserved = 4 + i + h
            for stamp, change in [("08-24", 50), ("08-30", 8), ("08-31", 0)]:
                supply.execute("INSERT INTO balances VALUES(?,?,?,?,?)",
                               (f"2025-{stamp}", hub, sku, free + reserved + change, reserved))
            incoming = (2 + h) * pack
            for state, eta, units in (("firm", "09-01", incoming), ("tentative", "09-01", 3*pack),
                                      ("firm", "09-16", 7*pack)):
                supply.execute("INSERT INTO inbound VALUES(?,?,?,?,?)",
                               (hub, sku, f"2025-{eta}", state, units))
            stock[hub + "/" + sku] = free + incoming
    book.save(work / "秋游备货.xlsx")
    book.close()


def build(work: Path) -> dict:
    """Create the August close and a sealed two-week September realization."""
    work.mkdir(parents=True)
    rng = Random(44113)
    cohorts = {key: Counter() for key in ("A", "B")}
    totals, stock, actual, by_month = Counter(), {}, Counter(), {}
    claims = []
    with (closing(sqlite3.connect(work / "渠道中台.db")) as mall,
          closing(sqlite3.connect(work / "履约网.db")) as supply,
          (work / "触达回传.csv").open("w", newline="", encoding="utf8") as f):
        mall.execute("""CREATE TABLE checkout(
          marketplace TEXT, serial INTEGER, placed TEXT, offer TEXT, node TEXT, contact TEXT,
          state TEXT, paid_fen INTEGER, PRIMARY KEY(marketplace,serial))""")
        supply.executescript("""
          CREATE TABLE assortment(market TEXT, listing TEXT, valid_from TEXT, sku TEXT,
                                  PRIMARY KEY(market,listing,valid_from));
          CREATE TABLE legs(market TEXT, ref INTEGER, leg INTEGER, debit_fen INTEGER,
                            PRIMARY KEY(market,ref,leg));
          CREATE TABLE balances(as_of TEXT, hub TEXT, sku TEXT, physical INTEGER, allocated INTEGER);
          CREATE TABLE inbound(hub TEXT, sku TEXT, dock_day TEXT, commitment TEXT, pieces INTEGER);
        """)
        _capacity(work, supply, stock)
        writer = csv.writer(f)
        writer.writerow(["触达编号", "分流日期", "站点", "分组"])
        mapping = {}
        for market in ("山集", "自营"):
            for since, offset in ([("2025-01-01", 1), ("2025-07-28", 4)] if market == "山集"
                                  else [("2025-01-01", 0)]):
                for i in range(len(GOODS)):
                    listing = f"P{(i+offset)%len(GOODS)}"
                    mapping[market, since, i] = listing
                    supply.execute("INSERT INTO assortment VALUES(?,?,?,?)", (market, listing, since, _sku(i)))
        serial = Counter()
        contact = 0
        for day in range(126):
            dt = (START + timedelta(days=day)).isoformat()
            trial = 70 <= day < 98
            future = day >= 112
            if future:
                rng = Random(18100 + day)
            for h, hub in enumerate(HUBS):
                for i, (_, price, cost, *_) in enumerate(GOODS):
                    trend = 1 + (day / 112) * (0.18 if i in {2, 3, 5} else -0.06)
                    season = (0.93, 0.85, 0.88, 0.96, 1.07, 1.32, 1.21)[day % 7]
                    traffic = FLOW[h][i] * trend * season * rng.uniform(.90, 1.10)
                    if future:
                        traffic *= LIFT[i] * (1.07, 0.91, 1.03)[h]
                    shortage = .32 if (h+i) % 3 == 0 and day >= 56 else .045
                    for _ in range(round(traffic)):
                        arm = ""
                        code = None
                        if trial:
                            contact += 1
                            arm = rng.choice(("A", "B"))
                            code = f"C{contact:06}"
                            writer.writerow([code, dt, hub, arm])
                            cohorts[arm]["assigned"] += 1
                        if rng.random() >= .162 + ((.061 if i == 3 else .014) if arm == "B" else 0):
                            continue
                        void = rng.random() < .038
                        if future:
                            if not void:
                                actual[hub + "/" + _sku(i)] += 1
                            continue
                        market = rng.choice(("山集", "自营"))
                        serial[market] += 1
                        ref = serial[market]
                        since = "2025-07-28" if market == "山集" and dt >= "2025-07-28" else "2025-01-01"
                        state = "VOID" if void else ("SHORT" if rng.random() < shortage else "SHIPPED")
                        paid = (price - (1800 if arm == "B" else 0)) if state == "SHIPPED" else 0
                        mall.execute("INSERT INTO checkout VALUES(?,?,?,?,?,?,?,?)",
                                     (market, ref, dt, mapping[market, since, i], hub, code, state, paid))
                        row = Counter({state: 1, "paid": paid, "orders": 1})
                        if state == "SHIPPED":
                            row["cost"] = cost
                            for n, fee in enumerate([680 + h*160 + i*40] + ([460] if rng.random() < .19 else [])):
                                supply.execute("INSERT INTO legs VALUES(?,?,?,?)", (market, ref, n, fee))
                                row["freight"] += fee
                            if rng.random() < .102:
                                amount = 1600 + 200 * i
                                final = rng.choice(("settled", "settled", "rejected"))
                                base = dict(channel=market, ticket=ref, credit_fen=amount)
                                claims.append(dict(**base, revision=1, decision="pending"))
                                claims.extend([dict(**base, revision=2, decision=final)] * (1 + (ref % 5 == 0)))
                                if final == "settled":
                                    row["credit"] = amount
                            row["profit"] = paid - cost - row["freight"] - row["credit"]
                        if arm:
                            cohorts[arm].update(row)
                        totals.update(row)
                        by_month.setdefault(dt[:7], Counter()).update(row)
        mall.commit()
        supply.commit()
    rng.shuffle(claims)
    pq.write_table(pa.Table.from_pylist(claims), work / "服务台补偿.parquet")
    (work / "运营交接.md").write_text(
        "岭野出行｜截至 2025 年 8 月 31 日收市，人民币。每笔提交只买一件。渠道单号各自独立，"
        "山集有过换码，仓网货号映射从生效日开始用。SHIPPED 已成交，SHORT 是因缺货拒单，"
        "VOID 是顾客自行放弃。前两者都消耗需求机会。实付已扣企业承担的券。"
        "经营贡献按下单日计实付减进货、全部运输段及客服净赔付，无其他变动费用。"
        "每单最多一案，取最高修订版，消息可能重投，settled 才付款且不收回商品。历史均已结清。\n\n"
        "7 月 21 日至 8 月 17 日的拉新实验覆盖全部到站资格用户，每人首次进入时独立等概率随机分组，"
        "只参加一次。A 不发券，B 自动抵 18 元，单次有效。当日每人至多一次提交，未提交者不会进渠道系统。"
        "两个渠道共用试验和仓容，分组不锁库存。其他日期无券。\n", encoding="utf8")
    (work / "秋游会签.md").write_text(
        "9 月 1 日至 14 日按无券基础盘备货。媒体给出相对平日同期的预计曝光系数，非保量承诺。"
        "现货扣占用，另加开卖前确定入库的货。9 月 1 日到货在开卖前完成，期中无补货。"
        "本次只从中心向三个仓预拨，发出立即到货。可不发，整箱，不能跨款混装，不能超过中心分款库存、"
        "干线箱位和 4,020 元总运费。当地库存只能供应本站。按财务约定，较不调拨多满足一件记表中补回贡献，"
        "只再扣本次干线运费。剩余可原价后售，无额外收益或残损。为会签保留每个仓款的需求判断、"
        "发货箱数、所占预算及预计增益。9 月中旬拿实际需求复盘。\n", encoding="utf8")
    return dict(total=dict(totals), months=by_month, cohorts=cohorts, opening=stock, realized=dict(actual))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.project), ensure_ascii=False, indent=2))
