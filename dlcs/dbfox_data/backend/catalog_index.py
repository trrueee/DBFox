"""Private lexical postings over reflected metadata. Never index rows or review notes."""
from __future__ import annotations

from difflib import SequenceMatcher
from hashlib import sha256
import heapq
import json
from itertools import groupby
import re
import sqlite3
import unicodedata
from collections.abc import Iterable

_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_HAN = re.compile(r"[\u3400-\u9fff]{3,}")
MAX_CATALOG_TOKENS = 32
STRIDE = 1 + 7 * MAX_CATALOG_TOKENS


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def compact(text: str) -> str:
    return "".join(_WORDS.findall(fold(text)))


def identifier_parts(value: str) -> list[str]:
    # Split before case-folding, including the last capital of an acronym.
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", value)
    return _WORDS.findall(fold(value))


def _excerpt(text, words):
    text = " ".join(text.split())
    if len(text) <= 144:
        return text
    normalized = fold(text)
    anchor = next((normalized.find(w) for w in sorted(words, key=len, reverse=True)
                   if w in normalized), 0)
    start = min(len(text) - 144, max(0, anchor - 42))
    return ("…" if start else "") + text[start:start + 144] + ("…" if start + 144 < len(text) else "")


def describe(hit, words, *, column, table_note, estimate=None):
    """Only enrich the displayed page. No row reads or private knowledge bodies."""
    if table_note:
        hit["table_comment"] = _excerpt(table_note, words)
    if estimate is not None and estimate >= 0:
        hit["row_count_estimate"] = estimate
    if column is not None:
        hit["data_type"] = column["data_type"]
        hit["nullable"] = bool(column["is_nullable"])
        if column["is_primary_key"]:
            hit["primary_key_member"] = True
        if column.get("is_foreign_key"):
            hit["foreign_key_member"] = True
        if column["comment"]:
            hit["column_comment"] = _excerpt(column["comment"], words)


def describe_match(db, database_id, hit, words):
    row = db.execute("""
        SELECT t.comment AS table_note, t.row_count_estimate, c.*
        FROM catalog_tables t LEFT JOIN catalog_columns c ON c.table_id=t.id AND c.column_name=?
        WHERE t.database_resource_id=? AND t.schema_name=? AND t.table_name=?
    """, (hit["column_name"], database_id, hit["schema_name"], hit["table_name"])).fetchone()
    if row is not None:
        describe(hit, words, column=dict(row) if row["column_name"] else None,
                 table_note=row["table_note"], estimate=row["row_count_estimate"])


def page(query, *, scope, cursor, limit, budget, ranked, enrich):
    """Keep a contiguous prefix per expression so a byte cut never skips candidates."""
    def position(n):
        stamp = json.dumps([scope, query, n], ensure_ascii=False).encode()
        return f"{n}.{sha256(stamp).hexdigest()}"

    offset = int(cursor.partition(".")[0]) if cursor else 0
    if cursor and position(offset) != cursor:
        raise ValueError("Search scope changed")
    rows = ranked(offset + limit + 1)
    if offset and len(rows) <= offset:
        raise ValueError("Invalid search position")
    visible = []
    for hit in rows[offset:offset + limit]:
        enrich(hit)
        size = len(json.dumps(hit, ensure_ascii=False).encode()) + len(query.encode()) + 32
        if visible and size > budget:
            break
        visible.append(hit)
        budget -= size
    end = offset + len(visible)
    return visible, position(end) if end < len(rows) else None


def tokens(query: str, limit: int, *, distinct_tables=False) -> tuple[str, ...]:
    # Keep literal identifiers intact. A Han sentence also contributes adjacent
    # pairs, so an unknown prefix/suffix doesn't erase all lexical evidence.
    words = re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+|[^\W_]+", fold(query))
    words = list(dict.fromkeys(words))
    # A guessed compound such as wind_speed_kph may not exist verbatim.
    # Keep the literal first and avoid flooding candidates with id or units.
    if distinct_tables:
        segments = (part for part in identifier_parts(query) if part.isascii() and len(part) >= 3)
        words = list(dict.fromkeys([*words, *segments]))
    pairs = (word[i:i+2] for word in words if _HAN.fullmatch(word) for i in range(len(word)-1))
    terms = tuple(dict.fromkeys([*words, *pairs]))
    if len(words) < limit < len(terms):
        # Sample across long descriptions, including the tail where the
        # requested field often occurs. Literal identifiers keep priority.
        extra = terms[len(words):]
        slots = limit - len(words)
        if slots == 1:
            return (*words, extra[-1])
        return (*words, *(extra[i * (len(extra) - 1) // (slots - 1)] for i in range(slots)))
    return terms[:limit]


def _terms(value: str):
    # Hex encoding keeps MATCH grammar independent of untrusted identifiers.
    for word in _WORDS.findall(value):
        for size in (1, 2, 3):
            for i in range(len(word)-size+1):
                yield "g" + word[i:i+size].encode().hex()


def _postings(name: str, comment: str) -> str:
    return " ".join(sorted(set(_terms(compact(name) + " " + fold(comment)))))


def initialize(db: sqlite3.Connection) -> None:
    """Backfill previous installations once, transactionally with the mapping."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_docs_v1'").fetchone():
        return
    # The write lock serializes first use by independent worker processes.
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_docs_v1'").fetchone():
        return
    db.execute("SAVEPOINT create_catalog_index")
    try:
        db.execute("""CREATE TABLE IF NOT EXISTS catalog_docs_v1(
            id INTEGER PRIMARY KEY, table_id TEXT NOT NULL REFERENCES catalog_tables(id) ON DELETE CASCADE,
            column_name TEXT, UNIQUE(table_id,column_name))""")
        db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS catalog_grams_v1
                      USING fts5(terms, detail=none, columnsize=0)""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS catalog_docs_delete_v1 AFTER DELETE ON catalog_docs_v1
                    BEGIN DELETE FROM catalog_grams_v1 WHERE rowid=OLD.id; END""")
        for row in db.execute("SELECT DISTINCT database_resource_id FROM catalog_tables"):
            index_database(db, row[0])
        db.execute("RELEASE create_catalog_index")
    except Exception:
        db.execute("ROLLBACK TO create_catalog_index")
        raise


def index_database(db: sqlite3.Connection, database_id: str) -> None:
    rows = db.execute("""
        SELECT id, NULL, table_name, comment FROM catalog_tables t WHERE database_resource_id=?
        AND NOT EXISTS (SELECT 1 FROM catalog_docs_v1 d WHERE d.table_id=t.id AND d.column_name IS NULL)
        UNION ALL
        SELECT t.id, c.column_name, c.column_name, c.comment FROM catalog_tables t
        JOIN catalog_columns c ON c.table_id=t.id WHERE t.database_resource_id=?
        AND NOT EXISTS (SELECT 1 FROM catalog_docs_v1 d WHERE d.table_id=t.id AND d.column_name=c.column_name)
    """, (database_id, database_id))
    for table_id, column, name, note in rows:
        key = db.execute("INSERT INTO catalog_docs_v1(table_id,column_name) VALUES (?,?)",
                         (table_id, column)).lastrowid
        db.execute("INSERT INTO catalog_grams_v1(rowid,terms) VALUES (?,?)", (key, _postings(name, note or "")))


def _match(words: tuple[str, ...]) -> str:
    clauses = []
    # A literal hit contains every contiguous part. Using the longest
    # necessary part also finds comments with underscores (indexed apart).
    # Compact identifiers still contain that part regardless of punctuation.
    for term in words:
        word = max(_WORDS.findall(term), key=len, default="")
        if not word:
            continue
        size = min(len(word), 3)
        grams = dict.fromkeys("g" + word[i:i+size].encode().hex() for i in range(min(16, len(word)-size+1)))
        clauses.append("(" + " AND ".join(grams) + ")")
    return " OR ".join(dict.fromkeys(clauses))


def _order(item):
    return -item["score"], item["schema_name"], item["name"], item["type"], item["table_name"]


def _noun_variants(words):
    """Weak evidence for whole English identifier segments in exploration mode."""
    variants = {}
    for word in words:
        if len(word) < 4 or not word.isascii() or not word.isalpha():
            continue
        if word.endswith("ies") and len(word) > 5:
            variants[word] = word[:-3] + "y"
        elif word.endswith("y") and word[-2] not in "aeiou":
            variants[word] = word[:-1] + "ies"
        elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
            variants[word] = word[:-1]
    return variants


def distinct_relations(items):
    """Input is clustered by physical table, before the top-k cut."""
    for _, group in groupby(items, key=lambda r: (r["schema_name"], r["table_name"])):
        yield min(group, key=_order)


def rank_objects(rows: Iterable, query: str, words: tuple[str, ...], limit: int,
                 *, distinct_tables=False) -> list[dict]:
    """Verify postings against original strings before ranking or limiting."""
    literal = fold(query)
    normalized = compact(query)
    variants = _noun_variants(words) if distinct_tables else {}
    # A user may describe an identifier in a different order. Reward a full
    # set of word boundaries, not repeated substrings or partial overlaps.
    parts = sorted(literal.split()) if len(words) > 1 else []
    if not words:
        return []
    # A short term such as "in" in a sentence must not match every "invoice".
    # Keep short standalone identifiers and identifier segments (e.g. "id").
    short = {w for w in words if len(w) < 3 and w.isascii() and w.isalpha()} if len(words) > 1 else set()

    def contains(text, word):
        return word in text and (word not in short or word in _WORDS.findall(text))

    def weight(word, leaf):
        if word == leaf:
            return 6
        # In a phrase, a word fragment ("are" in "shared") should not
        # outweigh an entire identifier even across several sibling columns.
        if len(words) > 1 and word.isascii() and word.isalpha() and word not in _WORDS.findall(leaf):
            return 1
        return 5

    def matches(group, support=None):
        for schema, table, column, comment, table_comment in group:
            name = table + "." + column if column else table
            leaf = fold(column or table)
            note = fold(comment or "")
            fields = []
            qualified = bool(schema) and fold(schema + "." + name) == literal
            literal_hits = {word: weight(word, leaf) for word in words if contains(leaf, word)}
            inflections = {}
            if distinct_tables:
                segments = identifier_parts(column or table)
                for word in literal_hits.keys() & set(segments):
                    literal_hits[word] = max(literal_hits[word], 5)
                inflections = {word: variant for word, variant in variants.items()
                               if word not in literal_hits and variant in segments}
                for word, variant in inflections.items():
                    literal_hits[word] = 5 if variant == leaf else 3
            comment_hits = [word for word in words if contains(note, word)]
            if qualified:
                tier, reason = 5, "qualified_name"
            elif literal in (fold(name), leaf):
                tier, reason = 4, "exact_name"
            elif literal == note:
                tier, reason = 3, "exact_comment"
            elif normalized and compact(leaf) == normalized:
                tier, reason = 2, "normalized_name"
            elif (len(parts) >= 2 and len(literal_hits) == len(words)
                  and sorted(_WORDS.findall(leaf)) == parts):
                tier, reason = 1, "identifier_terms"
            elif literal_hits or comment_hits:
                tier, reason = 0, "literal_match"
            else:
                continue
            # Require local evidence first. Then credit each additional term
            # once across the enclosing relation, never every column in it.
            score = tier * STRIDE + sum(literal_hits.values())
            # Among partial matches with equal evidence prefer the more
            # specific identifier, not the alphabetically first wide table.
            if not tier and literal_hits:
                score += max(map(len, literal_hits)) / (1 + len(name))
            score += 4 * len(set(comment_hits).difference(literal_hits))
            remaining = set(words).difference(literal_hits, comment_hits)
            for field, value in (("schema_name", schema), ("table_name", table if column else None),
                                 ("table_comment", table_comment if column else None)):
                if not value:
                    continue
                if qualified and field != "table_comment":
                    fields.append(field)
                elif tier == 4 and field == "table_name" and literal == fold(name):
                    fields.append(field)
                elif remaining and tier == 0:
                    context = fold(value)
                    hits = {w for w in remaining if contains(context, w)}
                    if hits:
                        score += sum(min(4, weight(w, context)) for w in hits)
                        fields.append(field)
                        remaining -= hits
            if tier in (2, 4, 5) or literal_hits:
                fields.append("column_name" if column else "table_name")
            if comment_hits or tier == 3:
                fields.append("comment")
            if support is not None and column:
                for word in (*literal_hits, *comment_hits):
                    candidate = (-literal_hits.get(word, 4), column)
                    if word not in support or candidate < support[word]:
                        support[word] = candidate
            item = dict(type="column" if column else "table", schema_name=schema, table_name=table,
                        column_name=column, name=name, score=float(score), reasons=[reason], matched_fields=fields)
            if len(words) > 1:
                item["matched_terms"] = [word for word in words if word not in remaining][:8]
            if inflections and not tier:
                if len(inflections) == len(literal_hits) and not comment_hits:
                    item["reasons"].clear()
                item["reasons"].append("possible_inflection")
                item["term_variants"] = inflections
            yield item, remaining if tier == 0 else None

    def candidates():
        if len(words) == 1:
            for item, _ in matches(rows):
                yield item
            return
        # The caller clusters each relation's fields together. Bound scratch
        # space by relation width and retain only lexical, same-relation evidence.
        for _, group in groupby(rows, key=lambda row: (row[0], row[1])):
            support = {}
            found = list(matches(group, support))
            for item, remaining in found:
                if remaining and item["column_name"]:
                    other = sorted(support[w] for w in remaining if w in support)
                    if other:
                        item["score"] -= sum(cost for cost, _ in other)
                        item["reasons"].append("same_table_columns")
                        item["related_columns"] = list(dict.fromkeys(c for _, c in other))[:4]
                yield item

    items = candidates()
    return heapq.nsmallest(limit, distinct_relations(items) if distinct_tables else items, key=_order)


def _similar_names(db, database_id, query, limit, distinct_tables):
    # Omit the middle boundary so that at least one anchor survives a
    # single substitution, deletion, insertion or adjacent transposition.
    key = compact(query)
    if not 7 <= len(key) <= 64 or not key.isascii() or not key.isalpha():
        return []
    half = (len(key) - 1) // 2
    expression = _match((key[:half], key[-half:]))
    rows = db.execute("""
        SELECT t.schema_name,t.table_name,d.column_name
        FROM catalog_grams_v1 g
        JOIN catalog_docs_v1 d ON d.id=g.rowid
        JOIN catalog_tables t ON t.id=d.table_id
        WHERE catalog_grams_v1 MATCH ? AND t.database_resource_id=?
    """ + (" ORDER BY d.table_id" if distinct_tables else ""), (expression, database_id))

    def candidates():
        matcher = SequenceMatcher(None, "", key, autojunk=False)
        for schema, table, column in rows:
            value = compact(column or table)
            if abs(len(value) - len(key)) > 1:
                continue
            matcher.set_seq1(value)
            if matcher.quick_ratio() < 0.85:
                continue
            similarity = matcher.ratio()
            matched = sum(block.size for block in matcher.get_matching_blocks())
            if similarity < 0.85 or matched < max(len(key), len(value)) - 1:
                continue
            yield dict(type="column" if column else "table", schema_name=schema, table_name=table,
                       column_name=column, name=table + "." + column if column else table,
                       score=round(similarity, 4), reasons=["similar_name"],
                       matched_fields=["column_name" if column else "table_name"])

    items = candidates()
    return heapq.nsmallest(limit, distinct_relations(items) if distinct_tables else items, key=_order)


def rank(db, database_id, query, words, limit, *, distinct_tables=False):
    expression = _match((*words, *_noun_variants(words).values()) if distinct_tables else words)
    if not expression:
        return []
    sql = """
        SELECT t.schema_name,t.table_name,d.column_name,
               CASE WHEN d.column_name IS NULL THEN t.comment ELSE c.comment END, t.comment
        FROM catalog_grams_v1 g
        JOIN catalog_docs_v1 d ON d.id=g.rowid
        JOIN catalog_tables t ON t.id=d.table_id
        LEFT JOIN catalog_columns c ON c.table_id=t.id AND c.column_name=d.column_name
        WHERE catalog_grams_v1 MATCH ? AND t.database_resource_id=?
    """
    # Exact single identifiers have the highest possible tier and equal
    # weights. Push their deterministic top-k into SQLite for frequent names.
    if not distinct_tables and len(words) == 1 and words[0] == fold(query):
        db.create_function("catalog_fold", 1, fold, deterministic=True)
        exact = db.execute(sql + """
            AND catalog_fold(coalesce(d.column_name,t.table_name))=?
            ORDER BY t.schema_name, CASE WHEN d.column_name IS NULL THEN t.table_name
                                   ELSE t.table_name || '.' || d.column_name END,
                     d.column_name IS NULL, t.table_name LIMIT ?
        """, (expression, database_id, words[0], limit)).fetchall()
        if len(exact) == limit:
            return rank_objects(exact, query, words, limit)
    if len(words) > 1 or distinct_tables:
        sql += " ORDER BY d.table_id"
    result = rank_objects(db.execute(sql, (expression, database_id)), query, words, limit,
                          distinct_tables=distinct_tables)
    if not result and re.fullmatch(r"[a-z_]+", fold(query)):
        return _similar_names(db, database_id, query, limit, distinct_tables)
    return result
