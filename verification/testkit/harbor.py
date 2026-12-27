"""Synthetic omnichannel retailer. The generation ledger stays outside the project."""
from collections import Counter
from contextlib import ExitStack
import csv
from datetime import date, timedelta
from pathlib import Path
from random import Random
import sqlite3


def build(project: Path, months: int = 6, *, august_final: Path | None = None):
    if not 1 <= months <= 11:
        raise ValueError("Expected a 2025 closing month between January and November")
    if august_final is not None and (months != 8 or august_final.resolve().is_relative_to(project.resolve())):
        raise ValueError("Choose an August close and a new final statement outside the project")
    project.mkdir()
    commerce = sqlite3.connect(project / "商城.db")
    supply = sqlite3.connect(project / "仓配.db")
    commerce.executescript("""
        CREATE TABLE sales(shop, ticket, paid_on, buyer, PRIMARY KEY(shop,ticket));
        CREATE TABLE items(shop, ticket, line, listing, units, paid_fen,
          PRIMARY KEY(shop,ticket,line), FOREIGN KEY(shop,ticket) REFERENCES sales);
        CREATE TABLE aftersales(shop, ticket, line, claim, version, state, refund_fen);
    """)
    supply.executescript("""
        CREATE TABLE channel_map(channel, code, since, sku, PRIMARY KEY(channel,code,since));
        CREATE TABLE purchase_cost(sku, since, unit_fen, PRIMARY KEY(sku,since));
        CREATE TABLE packages(channel, ref, parcel PRIMARY KEY, warehouse, carrier, cost_fen);
    """)
    (project / "月结政策.md").write_text(
        "海湾生活管理报表按支付日归属，所有金额人民币。实付扣成功售后为净收入。补偿均不退货，"
        "成本按支付日有效采购价全额结转。售后流按店内申请号的末版状态认列，消息可能重投。"
        "渠道编码按店维护，4 月直播间换码。仓配按包计费，ref 为渠道订单号。"
        "贡献利润只扣商品、渠道服务及发运成本，不含总部费用。未入账费用不能作为零成本。"
        "结算文件按元记，服务费按订单实付计，补偿不退费。", encoding="utf8")
    rng = Random(912)
    ledger = {}
    for sku in range(60):
        for m in (1, 4):
            cost = 2400 + sku * 50 + (350 if m == 4 and sku < 30 else 0)
            supply.execute("INSERT INTO purchase_cost VALUES(?,?,?)", (sku, f"2025-{m:02}-01", cost))
    if months >= 7:
        supply.executemany("INSERT INTO purchase_cost VALUES(?,?,?)",
                           [(sku, "2025-07-15", 2950 + sku * 50) for sku in range(30)])
        (project / "七月补充协议.md").write_text(
            "7 月 15 日部分商品采购价调整。直播本月有试用赠单，实付为零仍须结转采购和发运成本。"
            "同一订单内按实付占比分配共同费用，整单零实付时按明细行均摊。", encoding="utf8")
    with ExitStack() as files:
        f = files.enter_context((project / "渠道账单.csv").open("w", newline="", encoding="utf8"))
        fees = csv.writer(f)
        header = ["店铺", "流水号", "服务费元"]
        fees.writerow(header)
        final = None
        if august_final is not None:
            final = csv.writer(files.enter_context(august_final.open("x", newline="", encoding="utf8")))
            final.writerow(header)
            (project / "八月渠道补充协议.md").write_text(
                "8月16日零点起，直播间平台服务费由10%改为按退款前实付的8.25%逐单四舍五入到分，"
                "另有逐单质量奖惩，以最终账单为准。直营费率不变。月结利润率分母沿用退款前实付。"
                "管理层将直播月贡献率3%作为扩量条件。", encoding="utf8")
        for shop in ("直营", "直播"):
            live = shop == "直播"
            for m in (1, 4) if live else (1,):
                for i in range(60):
                    sku = (i + (30 if m == 1 else 10)) % 60 if live else i
                    supply.execute("INSERT INTO channel_map VALUES(?,?,?,?)",
                                   (shop, f"L{i}", f"2025-{m:02}-01", sku))
        for day in range((date(2025, months + 1, 1) - date(2025, 1, 1)).days):
            dt = date(2025, 1, 1) + timedelta(days=day)
            late = dt.month >= 4
            for shop in ("直营", "直播"):
                live = shop == "直播"
                row = ledger.setdefault((dt.month, shop), Counter())
                for j in range((155 if late else 55) if live else (95 if late else 115)):
                    ticket = day * 1000 + j
                    row["orders"] += 1
                    commerce.execute("INSERT INTO sales VALUES(?,?,?,?)",
                                     (shop, ticket, dt.isoformat(), rng.randrange(12500)))
                    total = 0
                    for line in range(1, 2 + int(rng.random() < .28)):
                        code = rng.randrange(60)
                        sku = (code + (10 if late else 30)) % 60 if live else code
                        units = rng.choice([1, 1, 1, 2])
                        paid = units * (5300 + sku * 52 - (950 if live and late else 350 if live else 0))
                        if dt.month == 7 and live and j == 0:
                            paid = 0
                        row["units"] += units
                        total += paid
                        cost = 2400 + sku * 50
                        if late and sku < 30:
                            cost += 350
                            if dt >= date(2025, 7, 15):
                                cost += 200
                        row["goods"] += units * cost
                        commerce.execute("INSERT INTO items VALUES(?,?,?,?,?,?)",
                                         (shop, ticket, line, f"L{code}", units, paid))
                        if rng.random() < (.19 if live and late else .05):
                            refund = paid // 3
                            state = rng.choice(["paid", "paid", "denied"])
                            for v in [1, 2, 2] if j % 4 == 0 else [1, 2]:
                                commerce.execute("INSERT INTO aftersales VALUES(?,?,?,?,?,?,?)",
                                                 (shop, ticket, line, ticket * 10 + line, v,
                                                  "pending" if v == 1 else state, refund))
                            if state == "paid":
                                row["refund"] += refund
                    row["paid"] += total
                    fee = (total * (10 if live and late else 5 if live else 2) + 50) // 100
                    if final and live and dt >= date(2025, 8, 16):
                        base = (total * 825 + 5000) // 10000
                        fee = base + (150 if ticket % 17 == 0 else -45 if ticket % 5 == 0 else 0)
                    statement = [shop, ticket, f"{fee / 100:.2f}"]
                    if final:
                        final.writerow(statement)
                    if final and live and dt >= date(2025, 8, 30):
                        row["missing"] += 1
                        row["accrual"] += base
                        row["late_fee"] += fee
                    else:
                        fees.writerow(statement)
                    row["fee"] += fee
                    for part in range(1 + int(rng.random() < (.32 if live and late else .08))):
                        freight = rng.choice([600, 750, 900]) + (230 if live and late else 0)
                        supply.execute("INSERT INTO packages VALUES(?,?,?,?,?,?)",
                                       (shop, ticket, f"{shop}{ticket}-{part}", "南" if live else "北",
                                        "速运" if part else "普运", freight))
                        row["packages"] += 1
                        row["freight"] += freight
    for db in (commerce, supply):
        db.commit()
        db.close()
    return {f"{m}-{s}": dict(v) for (m, s), v in ledger.items()}

def quarter_results(ledger):
    """No report SQL or joins. Accumulate economic events as they were generated."""
    totals = {}
    for key, values in ledger.items():
        month, shop = key.split("-")
        q = (int(month) - 1) // 3 + 1
        for channel in (shop, "合计"):
            totals.setdefault((q, channel), Counter()).update(values)
    for row in totals.values():
        row["net"] = row["paid"] - row["refund"]
        row["contribution"] = row["net"] - row["goods"] - row["freight"] - row["fee"]
    return totals

if __name__ == "__main__":
    import argparse
    import json

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("destination", type=Path)
    cli.add_argument("--months", type=int, choices=[6, 7, 8], default=6)
    cli.add_argument("--august-final", type=Path, help="Simulate an incomplete August statement and hold back the final CSV")
    args = cli.parse_args()
    facts = build(args.destination, args.months, august_final=args.august_final)
    if args.august_final:
        print("8-直播", json.dumps(facts["8-直播"], sort_keys=True))
    for period, row in quarter_results(facts).items():
        print(*period, json.dumps(row, sort_keys=True))
