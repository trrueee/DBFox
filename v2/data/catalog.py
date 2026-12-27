"""SQLite inverted index over names, commerce hints and confirmed workspace terms."""
from collections import defaultdict
import json
from pathlib import Path
import re
import shutil
import uuid

from relations import candidates, fold, profile_links
from sources import fingerprint, identifier, snapshot, source_path


# Retrieval only. These matches are not business definitions.
HINTS = {
    "订单 交易 单据 账单": "order transaction invoice",
    "单号 订单号 订单编号": "orderid orderno invoiceid invoiceno",
    "状态": "status state",
    "订单状态": "orderstatus",
    "用户 客户 顾客 买家 会员": "customer buyer user client",
    "用户编号 客户编号 买家编号 会员编号": "customerid buyerid userid clientid customeruniqueid",
    "匿名 匿名订单 已知买家": "knownbuyer anonymous",
    "商品 货品 产品": "product item sku stockcode",
    "商品编码 货号": "sku stockcode productid",
    "商品名称 品名 描述": "description productname title",
    "类目 类别 品类": "category",
    "销量 数量 件数": "quantity qty units",
    "价格 单价 售价": "price unitprice pricemills",
    "金额 总额 销售额 销售金额 营收 收入 成交额": "amount value revenue total sales price gmv",
    "销售额 销售金额 成交额": "qty quantity units",
    "成本": "cost",
    "利润 毛利": "profit margin",
    "运费": "freight shippingfee",
    "国家 市场": "country market",
    "地区 区域": "region province state",
    "城市": "city",
    "取消 撤销 退单": "cancelled canceled cancel",
    "退款 退货": "refund return",
    "日期 时间 下单": "date time timestamp createdat issuedday invoicedate",
    "下单时间 下单日期": "orderpurchasetimestamp createdat issuedday invoicedate",
    "月份 月份分布 月度 按月": "month",
    "周末": "weekend",
    "发货 发运 物流 配送 履约": "shipping delivery delivered shipment carrier",
    "签收时间 到货时间": "orderdeliveredcustomerdate deliveredat",
    "预计送达 预计到货": "orderestimateddeliverydate estimateddelivery",
    "支付 付款": "payment paid",
    "支付方式 付款方式": "paymenttype paymentmethod",
    "支付金额 付款金额 实付": "paymentvalue paymentamount paidamount",
    "分期 期数": "installments",
    "折扣 优惠": "discount coupon",
    "活动 营销 广告": "campaign marketing ad",
    "货仓 仓库": "warehouse",
    "库存": "inventory stock",
    "流量 来源 渠道": "traffic source channel",
    "访客 访客类型 新客 老客": "visitor visitortype",
    "访问 会话": "visit session",
    "转化 成交 购买": "purchased conversion revenue purchase",
    "浏览 页数 页面": "pages views pageviews",
    "商品页 商品浏览": "productpages productrelated",
    "管理页 后台页": "adminpages administrative",
    "信息页 资讯页": "infopages informational",
    "停留时长 访问时长": "duration",
    "跳出率": "bouncerates bouncerate",
    "退出率": "exitrates exitrate",
    "浏览器": "browser",
    "评分 星级": "score rating",
    "评价 评论": "review comment",
    "商家 卖家": "seller merchant",
}


def keywords():
    terms = defaultdict(set)
    for cn, en in HINTS.items():
        aliases = cn.split() + en.split()
        for token in aliases:
            terms[token].update(aliases)
    return terms


KEYWORDS = keywords()


def words(s):
    tokens = re.findall(r"[a-zA-Z0-9]+|[\u3400-\u9fff]+|[^\W_]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", s))
    return {fold(s), *(fold(t) for t in tokens)} - {""}


def postings(source):
    sid = source["source_id"]
    for table in source["tables"]:
        name = table["table"]
        for col in table["columns"]:
            field = col["name"]
            tokens = words(field)
            for token in tokens:
                yield sid, name, field, token, 8 if token == fold(field) else 5, f"字段 {field}"
            for token in words(name) | words(sid):
                yield sid, name, field, token, 2, f"表 {sid}.{name}"
            matched = tokens.intersection(KEYWORDS)
            for word in re.findall(r"[\u3400-\u9fff]+", field):
                matched.update(t for t in KEYWORDS if t in word)
            emitted = set(tokens)
            for match in sorted(matched, key=lambda t: (-len(t), t)):
                for term in sorted(KEYWORDS[match] - emitted):
                    yield sid, name, field, term, 6 if match == fold(field) else 4, f"电商候选 {term} → {match}"
                    emitted.add(term)


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sources (sid TEXT PRIMARY KEY, metadata TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS terms (sid TEXT, tbl TEXT, col TEXT, token TEXT, weight INTEGER, reason TEXT);
        CREATE INDEX IF NOT EXISTS tokens ON terms(token);
        CREATE INDEX IF NOT EXISTS term_source ON terms(sid);
        CREATE TABLE IF NOT EXISTS knowledge (
            sid TEXT, tbl TEXT, col TEXT, term TEXT, description TEXT, PRIMARY KEY(sid,tbl,col,term));
        CREATE TABLE IF NOT EXISTS validations (id TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS results (id TEXT PRIMARY KEY, body TEXT NOT NULL);
    """)
    # Rebuild the derived postings of older workspaces without reimporting data.
    if db.execute("PRAGMA user_version").fetchone()[0] < 1:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM terms WHERE weight < 20")
            for source in catalog(db):
                db.executemany("INSERT INTO terms VALUES (?,?,?,?,?,?)", postings(source))
            db.execute("PRAGMA user_version=1")


def catalog(db):
    return [json.loads(row[0]) for row in db.execute("SELECT metadata FROM sources ORDER BY sid")]


def get_source(db, sid):
    row = db.execute("SELECT metadata FROM sources WHERE sid=?", (sid,)).fetchone()
    if not row:
        raise ValueError(f"Unknown source {sid}")
    return json.loads(row[0])


def require_current(source):
    if source["fingerprint"] != fingerprint(source_path(source["path"])):
        raise ValueError(f"Source {source['source_id']} changed. Re-import it and validate again.")


def source_remove(db, source_id):
    with db:
        if not db.execute("DELETE FROM sources WHERE sid=?", (source_id,)).rowcount:
            raise ValueError("Unknown source")
        db.execute("DELETE FROM knowledge WHERE sid=?", (source_id,))
        db.execute("DELETE FROM terms WHERE sid=?", (source_id,))
    return {"removed": True}


def source_add(db, path, source_id=None):
    file = source_path(path)
    sid = source_id or identifier(file.stem)
    if not re.fullmatch(r"[^\d\W]\w{0,127}", sid) or sid.lower() != identifier(sid) or sid.lower().startswith("result_"):
        raise ValueError("Use a simple source identifier without spaces, starting with a letter")
    sid = sid.lower()
    mark = fingerprint(file)
    folder = Path(".dbfox/data/sources") / uuid.uuid4().hex
    folder.mkdir(parents=True)
    try:
        source = snapshot(file, folder, sid)
        source["fingerprint"] = mark
        require_current(source)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM sources WHERE sid=?", (sid,)).fetchone():
                previous = get_source(db, sid)
                if previous["path"] != source["path"]:
                    raise ValueError("This source id is in use. Choose another or remove it first.")
                if previous["fingerprint"] == mark:
                    shutil.rmtree(folder)
                    return previous
                db.execute("DELETE FROM knowledge WHERE sid=?", (sid,))
                db.execute("DELETE FROM terms WHERE sid=?", (sid,))
            db.execute("INSERT OR REPLACE INTO sources VALUES (?,?)", (sid, json.dumps(source)))
            db.executemany("INSERT INTO terms VALUES (?,?,?,?,?,?)", postings(source))
        return source
    except BaseException:
        if folder.exists():
            shutil.rmtree(folder)
        raise


def current(source):
    try:
        require_current(source)
    except (ValueError, OSError):
        return False
    return True


def schema_inspect(db, source_id, table, profile_relations=False):
    if type(profile_relations) is not bool:
        raise ValueError("Expected profile_relations to be a boolean")
    source = get_source(db, source_id)
    require_current(source)
    meta = next((t for t in source["tables"] if t["table"] == table), None)
    if not meta:
        raise ValueError("Unknown table")
    knowledge = [dict(column=c, term=t, description=d) for c, t, d in db.execute(
        "SELECT col,term,description FROM knowledge WHERE sid=? AND tbl=? ORDER BY term", (source_id, table))]
    links = []
    tables = {}
    for other in [source, *(s for s in catalog(db) if s["source_id"] != source_id)]:
        sid = other["source_id"]
        relations = []
        for i, dest in enumerate(other["tables"]):
            tables[sid, dest["table"]] = other, i
            relations.extend(candidates(source_id, meta, sid, dest))
        if relations and (sid == source_id or current(other)):
            links.extend(relations)
    if profile_relations and links:
        profile_links(tables, (source_id, table), links)
    return dict(meta, source_id=source_id, revision=source["revision"], knowledge=knowledge, relations=links)


def knowledge_set(db, source_id, table, column, term, description="", remove=False):
    term = term.strip()
    if not fold(term) or len(term) > 64:
        raise ValueError("Choose a business term of 1–64 characters")
    with db:
        db.execute("BEGIN IMMEDIATE")
        meta = schema_inspect(db, source_id, table)
        if column not in {c["name"] for c in meta["columns"]}:
            raise ValueError("Unknown column")
        key = (source_id, table, column, term)
        db.execute("DELETE FROM knowledge WHERE sid=? AND tbl=? AND col=? AND term=?", key)
        db.execute("DELETE FROM terms WHERE sid=? AND tbl=? AND col=? AND reason=?",
                   (*key[:3], "确认口径 " + term))
        if not remove:
            db.execute("INSERT INTO knowledge VALUES (?,?,?,?,?)", (*key, description))
            db.execute("INSERT INTO terms VALUES (?,?,?,?,?,?)",
                       (*key[:3], fold(term), 20, "确认口径 " + term))
    return schema_inspect(db, source_id, table)


def schema_search(db, query, source_id=None, limit=15):
    if type(limit) is not int or not 1 <= limit <= 100 or not fold(query) or len(query) > 512:
        raise ValueError("Expected a search query up to 512 characters and a limit from 1 to 100")
    # Match embedded CJK terms without requiring a tokenizer dictionary.
    tokens = words(query)
    for phrase in re.findall(r"[\u3400-\u9fff]+", query):
        tokens.update(phrase[i:j] for i in range(len(phrase))
                      for j in range(i + 2, min(len(phrase), i + 64) + 1))
    knowledge = defaultdict(list)
    folded = fold(query)
    for sid, table, col, term, description in db.execute(
            "SELECT * FROM knowledge WHERE ? IS NULL OR sid=? ORDER BY term", (source_id, source_id)):
        if fold(term) in folded:
            tokens.add(fold(term))
            knowledge[sid, table, col].append(dict(term=term, description=description))
    hits = {}
    matched = defaultdict(set)
    for sid, table, col, token, weight, reason in db.execute("""
            SELECT sid,tbl,col,token,weight,reason FROM terms
            WHERE token IN (SELECT value FROM json_each(?)) AND (? IS NULL OR sid=?)
            ORDER BY weight DESC, token, reason
            """, (json.dumps(sorted(tokens)), source_id, source_id)):
        key = sid, table, col
        hit = hits.setdefault(key, dict(source_id=sid, table=table, column=col, score=0, reasons=[]))
        if reason not in hit["reasons"]:
            hit["score"] += weight + int(token == folded)
            hit["reasons"].append(reason)
        if weight > 2:
            matched[key].add(token)
    sources = {sid: src for sid in sorted({k[0] for k in hits}) if current(src := get_source(db, sid))}
    tables = {(sid, t["table"]): t for sid, src in sources.items() for t in src["tables"]}
    ranked = sorted((k for k in hits if k[:2] in tables), key=lambda k: (-hits[k]["score"], k))
    counts = defaultdict(int)
    for key in ranked:
        for token in matched[key]:
            counts[token] += 1
    selected = ranked[:limit]
    selected_tables = list(dict.fromkeys(k[:2] for k in selected))
    # Include direct join evidence once per table, not on every column.
    seen = set()
    out = []
    for key in selected:
        hit = hits[key]
        if key in knowledge:
            hit["knowledge"] = knowledge[key]
        ambiguous = {t: counts[t] for t in sorted(matched[key]) if counts[t] > 1}
        if ambiguous:
            hit["ambiguities"] = ambiguous
        origin = key[:2]
        if origin not in seen:
            seen.add(origin)
            links = [link for dest in selected_tables if dest != origin
                     for link in candidates(key[0], tables[origin], dest[0], tables[dest])]
            if links:
                hit["relations"] = links[:5]
        out.append(hit)
    return out
