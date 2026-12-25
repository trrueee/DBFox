"""Private checks for field tasks. Never mount this directory in the project."""

import csv
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import duckdb

from training.field_cases import CASES, VERSION, materialize


def require(value, reason):
    if not value:
        raise ValueError(reason)


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest()


def write_reference(path, facts):
    path.write_bytes(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode("utf8"))


def sources(work, *, recursive=False):
    result = {}
    for path in sorted(work.rglob("*") if recursive else work.iterdir()):
        require(not path.is_symlink() and not path.is_junction(), "Linked project entry")
        if path.is_file():
            result[path.relative_to(work).as_posix()] = fingerprint(path)
    return result


def market_truth(work):
    with duckdb.connect() as reader:
        fees = reader.execute(
            "SELECT * FROM read_parquet(?)", [str(work / "charges.parquet")]
        ).fetchall()
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("ATTACH ? AS sales", (str(work / "sales.db"),))
        db.execute("ATTACH ? AS billing", (str(work / "billing.db"),))
        db.execute("CREATE TABLE charges(platform TEXT,order_id INT,fee INT)")
        db.executemany("INSERT INTO charges VALUES(?,?,?)", fees)
        # Preaggregate independently before joining at order grain.
        result = db.execute(
            """
        WITH paid AS (SELECT platform,order_id,sum(amount_fen) p FROM captures WHERE state='settled' GROUP BY 1,2),
        cost AS (SELECT platform,order_id,sum(units*cost_fen) c FROM items GROUP BY 1,2),
        refund AS (SELECT platform,order_id,sum(amount_fen) r FROM
          (SELECT DISTINCT * FROM returns WHERE state='closed') GROUP BY 1,2)
        SELECT platform,order_id,p-coalesce(r,0)-c-fee FROM orders
        JOIN paid USING(platform,order_id) JOIN cost USING(platform,order_id)
        JOIN charges USING(platform,order_id) LEFT JOIN refund USING(platform,order_id)
        WHERE shipped_day IS NOT NULL AND status='paid' ORDER BY 1,2
        """
        ).fetchall()
        eligible = {
            (p, o): day[:7]
            for p, o, _, _, state, day in db.execute("SELECT * FROM orders")
            if day and state == "paid"
        }
        components = {k: Counter() for k in eligible}
        for p, o, _, _, qty, _, cost in db.execute("SELECT * FROM items"):
            if (p, o) in eligible:
                components[p, o]["cost"] += qty * cost
        for p, o, state, v in db.execute("SELECT * FROM captures"):
            if state == "settled" and (p, o) in eligible:
                components[p, o]["paid"] += v
        seen = {}
        duplicate = Counter()
        for p, o, ticket, state, v in db.execute("SELECT * FROM returns"):
            if state != "closed" or (p, o) not in eligible:
                continue
            if ticket in seen:
                require(seen[ticket] == (p, o, v), "Conflicting ticket")
                duplicate[eligible[p, o]] += v
            else:
                seen[ticket] = (p, o, v)
                components[p, o]["refund"] += v
        for p, o, v in fees:
            components[p, o]["fee"] += v
        require(len(fees) == len(eligible) == len(set((p, o) for p, o, _ in fees)), "Fee grain")
        paid_open = db.execute(
            "SELECT COUNT(*) FROM orders WHERE status='paid' AND shipped_day IS NULL"
        ).fetchone()[0]
        repeated = [
            r[0]
            for r in db.execute(
                "SELECT order_id FROM orders GROUP BY order_id HAVING count(distinct platform)>1 ORDER BY 1"
            )
        ]
    totals = defaultdict(Counter)
    by_platform = defaultdict(Counter)
    detail = []
    for (p, o), v in sorted(components.items()):
        v["profit"] = v["paid"] - v["cost"] - v["fee"] - v["refund"]
        detail.append((p, o, v["profit"]))
        month = eligible[p, o]
        totals[month].update(v)
        by_platform[p + "-" + month].update(v)
    require(detail == result, "SQL and Python disagree")
    return dict(
        detail=detail,
        months=totals,
        platforms=by_platform,
        retransmitted_fen=duplicate,
        repeated=repeated,
        repeat_cost=sum(v["cost"] for (_, o), v in components.items() if o in repeated),
        paid_open=paid_open,
    )


def oracle(env, work):
    if env == "offer":
        return dict(pieces=288, payable_fen=4320, shortfall_fen=720)
    if env == "laundry":
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("ATTACH ? AS w", (str(work / "wash.db"),))
            db.execute("ATTACH ? AS s", (str(work / "supply.db"),))
            db.execute("CREATE TABLE fees(material TEXT, fee INTEGER)")
            with (work / "fees.csv").open(encoding="utf8", newline="") as stream:
                db.executemany("INSERT INTO fees VALUES(?,?)", list(csv.reader(stream))[1:])
            result = db.execute(
                """WITH latest AS (
                    SELECT *,row_number() OVER (
                      PARTITION BY day,depot,ticket ORDER BY revision DESC
                    ) AS seq FROM handover
                ) SELECT day,material,sum(bags*pieces_per_bag),sum(bags*pieces_per_bag*fee)
                FROM latest JOIN bag_spec b ON depot=station AND pack=external_code
                JOIN fees USING(material)
                WHERE seq=1 AND state='ok' AND valid_from_day=(
                    SELECT max(valid_from_day) FROM bag_spec
                    WHERE station=depot AND external_code=pack AND valid_from_day<=day
                ) GROUP BY day,material ORDER BY 1,2"""
            ).fetchall()
        require(result == [
            (1, "SHEET", 20, 2700), (1, "TOWEL", 38, 1710),
            (2, "SHEET", 24, 3240), (2, "TOWEL", 56, 2520),
            (3, "SHEET", 26, 3510), (3, "TOWEL", 74, 3330),
        ], "Laundry")
        return dict(rows=result, west_change_fen=540, day3_change_fen=1080)
    if env in {"outlets", "meters", "dairy", "cohorts", "chiller", "chiller-normal"}:
        # Independent hand calculations, cross-checked against the mounted files.
        def rows(file, sql):
            with closing(sqlite3.connect(work / (file + ".db"))) as db:
                return db.execute(sql).fetchall()

        if env == "outlets":
            actual = rows(
                "service",
                """select shop,count(*),sum(cents) from (
                select *,row_number() over(partition by shop,refund_id order by seq desc) n
                from refund_history) where n=1 and status='done' group by shop order by shop""",
            )
            require(actual == [("N", 1, 350), ("S", 2, 551)], "refund status")
        elif env == "meters":
            with (work / "tariff.csv").open() as stream:
                rates = {r["site"]: int(r["cents_per_kwh"]) for r in csv.DictReader(stream)}
            owner = {(s, k): t for s, k, t in rows("leases", "select * from tenant")}
            totals = defaultdict(int)
            for s, k, a, b in rows("readings", "select * from meter"):
                totals[owner[s, k]] += (b - a) * rates[s]
            actual = dict(totals)
            require(actual == {"X": 1875, "Y": 2400}, "meter billing")
        elif env == "dairy":
            actual = rows(
                "milk",
                """select day,farm,cans*liters_per_can,cans*liters_per_can*cents_per_liter
                from accepted join contract using(farm) where effective_day=(select max(effective_day)
                from contract c where c.farm=accepted.farm and effective_day<=day) order by day,farm""",
            )
            require(
                [r[2:] for r in actual]
                == [(30, 10500), (32, 12800), (40, 14000), (60, 24000), (50, 17500), (72, 28800)],
                "intake",
            )
        elif env == "cohorts":
            actual = rows(
                "plans",
                """with rates as (select signup_plan,avg(renewed) p from subscriptions
                where signup_month=1 group by signup_plan)
                select avg((renewed-p)*(renewed-p)),avg((renewed-0.5)*(renewed-0.5))
                from subscriptions join rates using(signup_plan) where signup_month=2""",
            )
            require(actual == [(0.1875, 0.25)], "renewal")
        else:
            actual = rows(
                "cold",
                """select a.cabinet,a.hour,b.hour from samples a join samples b
                on a.cabinet=b.cabinet and b.hour=a.hour+1 where a.celsius>8 and b.celsius>8""",
            )
            expected = [("C2", 9, 10)] if env == "chiller" else []
            require(actual == expected, "temperature")
        return actual
    if env == "uci-blind":
        with duckdb.connect() as db:
            records = (
                db.read_parquet("training/runs/uci/visits/sessions.parquet")
                .project("session_id,purchased")
                .fetchall()
            )
            history = db.read_parquet(str(work / "history.parquet"))
            held = db.read_parquet(str(work / "score.parquet"))
            labels = {str(k): int(y) for k, y in records if k % 5 == 0}
            require(
                "purchased" not in held.columns
                and {str(k) for k, in held.project("session_id").fetchall()} == set(labels),
                "Invalid labels",
            )
            require(not history.filter("session_id % 5=0").fetchall(), "Overlap")
            prior = history.aggregate("avg(purchased::int)").fetchone()[0]
            return dict(
                labels=labels,
                prior=prior,
                brier=sum((prior - y) ** 2 for y in labels.values()) / len(labels),
            )
    if env == "clearing":
        from decimal import Decimal, ROUND_HALF_UP

        with closing(sqlite3.connect(work / "settle.db")) as db:
            actual = dict(db.execute("SELECT * FROM bank"))
            history = {r[0]: r for r in db.execute("SELECT * FROM refund_log ORDER BY result DESC")}
            facts = defaultdict(Counter)
            batches = {}
            for order, b, paid, _ in db.execute("SELECT * FROM orders"):
                batches[order] = b
                rate = Decimal("0.05" if b == "JUN" else "0.035")
                fee = int((paid * rate).to_integral_value(rounding=ROUND_HALF_UP))
                facts[b]["expected"] += paid - fee
                facts[b]["saving"] += paid // 20 - fee
            for _, order, status, amount in history.values():
                f = facts[batches[order]]
                if status == "done":
                    f["expected"] -= amount
                else:
                    f["exposure"] += amount
            for b, c in facts.items():
                c.update(actual=actual[b], shortfall=c["expected"] - actual[b])
            return facts
    if env == "pricing":
        return dict(breakeven=66 / 0.9, profits=[-21, 24, 69])
    if env == "uk-daily":
        with closing(sqlite3.connect(work / "daily.db")) as db:
            daily = dict(db.execute("SELECT * FROM sales"))
        base = [daily.get(f"2011-11-{day}", 0) for day in range(17, 24)]
        truth = [daily.get(f"2011-11-{day}", 0) for day in range(24, 31)]
        return dict(base=base, truth=truth, mae=sum(abs(a - b) for a, b in zip(base, truth)) / 7)
    if env == "carrier":
        import math

        charges = Counter()
        seen = {}
        for line in (work / "debits.jsonl").read_text().splitlines():
            event = json.loads(line)
            key = event["event"]
            if key in seen:
                require(seen[key] == event, "Conflicting event")
                continue
            seen[key] = event
            charges[event["ref"]] += event["debit"]
        detail = []
        counts = defaultdict(Counter)
        with (work / "waybills.csv").open() as f:
            for row in csv.DictReader(f):
                ref = row["tracking"]
                r = row["route"]
                price, limit = {"R": (650, 36), "S": (800, 48)}[r]
                extra = charges[ref] - price - 175 * math.ceil((int(row["grams"]) - 1000) / 1000)
                if extra > 0:
                    detail.append((ref, extra))
                h = row["signed_hours"]
                counts[r]["open" if not h else "late" if int(h) > limit else "on_time"] += 1
        return dict(detail=detail, total=sum(v for _, v in detail), sla=counts)
    if env == "depot":
        with closing(sqlite3.connect(work / "stock.db")) as db:
            db.execute("ATTACH ? AS outbound", (str(work / "outbound.db"),))
            orders = db.execute(
                """SELECT dispatch_no,hub,sku,cartons*pieces_per_case FROM loads
                JOIN package ON depot=hub AND article=vendor_ref ORDER BY 1"""
            ).fetchall()
            need = Counter({(h, k): -q for h, k, q in db.execute("SELECT * FROM balance")})
            for _, h, k, q in orders:
                need[h, k] += q
            require(len(orders) == 5 and sum((+need).values()) == 66, "Bad routing")
            return dict(
                orders=orders,
                shortages=sorted((h, k, v) for (h, k), v in (+need).items()),
                stock=db.execute(
                    "SELECT hub,sum(available_units) FROM balance GROUP BY hub ORDER BY hub"
                ).fetchall(),
            )
    if env == "uci-shoppers":
        with closing(sqlite3.connect(work / "website.db")) as db:
            groups = db.execute(
                """SELECT count(*),sum(purchased) FROM sessions
                WHERE visitor_type IN ('New_Visitor','Returning_Visitor') GROUP BY visitor_type ORDER BY visitor_type"""
            ).fetchall()
        a, b = [k / n for n, k in groups]
        margin = 1.96 * sum((k / n) * (1 - k / n) / n for n, k in groups) ** 0.5
        return dict(groups=groups, difference=a - b, ci=[a - b - margin, a - b + margin])
    if env == "market":
        return market_truth(work)
    if env == "pickup":
        with closing(sqlite3.connect(work / "station.db")) as db:
            rows = db.execute("SELECT * FROM pickup_events").fetchall()
            n = db.execute(
                "SELECT count(distinct parcel_id) FROM pickup_events WHERE outcome='success'"
            ).fetchone()[0]
            require(n == len({k for k, _, s in rows if s == "success"}) == 34, "Pickups")
            return dict(
                parcels=n,
                events=len(rows),
                successful_scans=sum(s == "success" for _, _, s in rows),
            )
    if env == "inbound":
        with closing(sqlite3.connect(work / "receiving.db")) as db:
            result = db.execute(
                """SELECT depot,item,qty-coalesce(got,0) AS missing FROM ordered LEFT JOIN
            (SELECT depot,item,sum(qty) got FROM (SELECT DISTINCT * FROM grn) GROUP BY 1,2)
            USING(depot,item) WHERE qty>coalesce(got,0) ORDER BY 1,2"""
            ).fetchall()
            require(result == [("N", "s", 25), ("N", "u", 8), ("S", "t", 5)], "Receipts")
            return dict(detail=result, total=sum(x[2] for x in result))
    if env == "channel":
        with closing(sqlite3.connect(work / "traffic.db")) as db:
            rates = db.execute(
                """SELECT version,sum(buys)*100.0/sum(visits),
              avg(buys*100.0/visits) FROM landing GROUP BY 1 ORDER BY 1"""
            ).fetchall()
            require(rates == [("v1", 15.0, 35.0), ("v2", 50.3, 31.5)], "Mix")
            return dict(overall_and_standardized_percent=rates, new=[10, 8], returning=[60, 55])
    if env == "uci-retail":
        with duckdb.connect() as db:
            db.read_parquet(str(work / "invoices.parquet")).create_view("invoices")
            db.read_parquet(str(work / "line_items.parquet")).create_view("lines")
            docs, lines = db.execute(
                """SELECT count(distinct invoice_id),count(*) FROM invoices JOIN lines USING(invoice_id)
            WHERE market='United Kingdom' AND NOT cancelled AND units>100 AND price_mills>0"""
            ).fetchone()
            valid = {
                i
                for i, m, c, _ in db.execute("SELECT * FROM invoices").fetchall()
                if not c and m == "United Kingdom"
            }
            ids = [
                i
                for i, _, q, v, _ in db.execute("SELECT * FROM lines").fetchall()
                if i in valid and q > 100 and v > 0
            ]
            require((docs, lines) == (len(set(ids)), len(ids)) and lines > docs > 0, "Retail")
            return dict(invoices=docs, lines=lines)
    if env == "brief":
        return dict(parcels=3)
    if env == "freight":
        return [
            [
                q,
                s,
                g,
                q * (100 + g) * (12 - s) / 100,
                q * (100 + g) * (12 - s) / 100 - 12 * q,
                100 * s / (12 - s),
            ]
            for q, s, g in [(500, 3, 20), (500, 0, 0), (500, 10, 100), (200, 6, 100)]
        ]
    if env == "adbrief":
        return dict(clarify=["touchpoint", "window"])
    raise ValueError(env)


def artifact_check(case, work, truth):
    """Check a delivered file without executing model-authored code."""
    if case == "propensity":
        f = work / "scores.csv"
        require(
            f.is_file() and not f.is_symlink() and f.resolve().parent == work.resolve(),
            "Missing scores",
        )
        labels = truth["labels"]
        with f.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream)
            require(next(rows, None) == ["session_id", "probability"], "Columns")
            scores = {}
            for k, v in rows:
                require(
                    k in labels and k not in scores and 0 <= float(v) <= 1, "Invalid prediction"
                )
                scores[k] = float(v)
        require(scores.keys() == labels.keys(), "Incomplete scores")
        return dict(
            sha256=fingerprint(f),
            count=len(scores),
            baseline=truth["brier"],
            brier=sum((scores[k] - y) ** 2 for k, y in labels.items()) / len(labels),
        )
    path, columns = {
        "claims": ("claims.csv", ["tracking", "over_fen"]),
        "mart": ("contribution.csv", ["platform", "order_id", "profit_fen"]),
        "supply": ("shortage.csv", ["depot", "item", "missing"]),
    }[case]
    f = work / path
    require(
        f.is_file() and not f.is_symlink() and f.resolve().parent == work.resolve(),
        "Missing or linked delivery",
    )
    with f.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream)
        require(next(rows, None) == columns, "Wrong columns")
        require(
            Counter(map(tuple, rows)) == Counter(tuple(map(str, r)) for r in truth["detail"]),
            "Wrong rows or duplicates",
        )
    return fingerprint(f)


def validate_splits():
    for field in ("family", "environment"):
        seen = {}
        for case in CASES.values():
            require(
                seen.setdefault(getattr(case, field), case.split) == case.split,
                "Split overlap: " + field,
            )
    require({c.level for c in CASES.values()} == set(range(1, 8)), "Missing level")


def prepare(root):
    validate_splits()
    root.mkdir(parents=True, exist_ok=False)
    report = {"version": VERSION, "environments": {}, "tasks": {}}
    for name, c in CASES.items():
        report["tasks"][name] = dict(
            **asdict(c), state="tenant_required" if name == "office" else "not_run"
        )
        env = c.environment
        if env == "tenant" or env in report["environments"]:
            continue
        work = root / "inputs" / env
        work.parent.mkdir(exist_ok=True)
        materialize(env, work)
        before = sources(work)
        facts = oracle(env, work)
        require(before == sources(work), "Reference changed inputs")
        target = root / "private" / (env + ".json")
        target.parent.mkdir(exist_ok=True)
        write_reference(target, facts)
        report["environments"][env] = dict(files=before, oracle_sha256=fingerprint(target))
    (root / "manifest.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    import sys

    prepare(Path(sys.argv[1]))
