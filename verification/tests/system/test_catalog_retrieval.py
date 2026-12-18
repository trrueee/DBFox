"""Catalog ranking regressions and a local, opt-in public schema experiment."""

from collections import Counter, defaultdict
from contextlib import closing
from itertools import combinations
from pathlib import Path
from random import Random
import re
import sqlite3
from statistics import median
from time import perf_counter

from dlcs.dbfox_data.backend import catalog_index as idx


def _index(db, tables):
    db.executescript("""
        CREATE TABLE catalog_tables(id TEXT PRIMARY KEY, database_resource_id TEXT, schema_name TEXT,
            table_name TEXT, comment TEXT, UNIQUE(database_resource_id,schema_name,table_name));
        CREATE INDEX ix_catalog_tables_database_order
            ON catalog_tables(database_resource_id,schema_name,table_name,id);
        CREATE TABLE catalog_columns(table_id TEXT,column_name TEXT,comment TEXT,PRIMARY KEY(table_id,column_name));
        CREATE INDEX ix_catalog_columns_name ON catalog_columns(column_name,table_id);
    """)
    db.executemany("INSERT INTO catalog_tables VALUES (?,'git','public',?,NULL)", ((t, t) for t in tables))
    db.executemany("INSERT INTO catalog_columns VALUES (?,?,NULL)",
                   ((t, c) for t, cols in tables.items() for c in cols))
    idx.initialize(db)
    db.commit()


def _search(db, query, limit=5):
    return idx.rank(db, "git", query, idx.tokens(query, idx.MAX_CATALOG_TOKENS), limit)


def test_cross_column_evidence_stays_in_relation():
    rows = [
        ("archive", "a", "v", "金额", None),
        ("archive", "b", "u", "到账", None),
        ("live", "z", "a", "到账", None),
        ("live", "z", "b", "金额", None),
    ]
    result = idx.rank_objects(rows, "到账金额", idx.tokens("到账金额", 32), 4)
    assert [(r["name"], r.get("related_columns")) for r in result] == [
        ("z.a", ["b"]), ("z.b", ["a"]), ("a.v", None), ("b.u", None),
    ]


def test_similarity_only_on_misses_and_within_database():
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, {"customers": ["CustomerId"], "customer": ["sku_17"]})
        db.execute("INSERT INTO catalog_tables VALUES ('private','other','public','customres',NULL)")
        idx.index_database(db, "other")
        hit, = _search(db, "customres")
        assert hit["name"] == "customers" and hit["reasons"] == ["similar_name"]
        assert _search(db, "cutomer_id")[0]["name"] == "customers.CustomerId"
        assert not _search(db, "sku_18")
        assert not _search(db, "customer.customres")[0]["reasons"] == ["similar_name"]
        assert [r["name"] for r in _search(db, "customers")] == ["customers"]


def test_whole_identifier_words_outrank_longer_substrings():
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, {"archived_point_sample": [], "sample_point": [], "points_sample": []})
        first = _search(db, "point sample")[0]
        assert first["name"] == "sample_point" and first["reasons"] == ["identifier_terms"]


def test_table_discovery_expands_whole_segments_only_and_preserves_exact_names():
    tables = {"policy": [], "policies": [], "A": ["PolicyId"], "B": ["policymaker"]}
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, tables)
        assert [r["name"] for r in _search(db, "policies")] == ["policies"]
        hits = idx.rank(db, "git", "policies", ("policies",), 5, distinct_tables=True)
        assert [r["name"] for r in hits] == ["policies", "policy", "A.PolicyId"]
        assert hits[1]["term_variants"] == {"policies": "policy"}
        assert hits[2]["reasons"] == ["possible_inflection"]
        assert idx.rank(db, "git", "policy", ("policy",), 5, distinct_tables=True)[1]["name"] == "policies"


def test_guessed_compound_keeps_literal_and_ignores_short_suffix_in_table_mode():
    query = "wind_speed_id"
    assert idx.tokens(query, 32) == (query,)
    words = idx.tokens(query, 32, distinct_tables=True)
    assert words == (query, "wind", "speed")
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, {"a": ["id"], "b": ["wind", "speed"], "c": [query]})
        hits = idx.rank(db, "git", query, words, 5, distinct_tables=True)
        assert [r["table_name"] for r in hits] == ["c", "b"]


def test_question_fragments_do_not_outrank_identifiers():
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, {"archive": ["shared_setting", "stored_weight", "invoice"],
                    "floats": ["sensor_id", "az"], "sensors": ["name"]})
        assert _search(db, "Where are sensors stored?")[0]["name"] == "sensors"
        assert _search(db, "in an unknown") == []
        assert _search(db, "find az id")[0]["name"] == "floats.az"
        assert _search(db, "in")[0]["name"] == "archive.invoice"


def test_partial_tie_break_and_sibling_support_use_the_same_ranking_in_memory():
    tables = {"a_legacy_settings": ["flow_enabled"], "flows": ["id"], "sensor": ["flow_id", "level", "at"]}
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, tables)
        assert _search(db, "flow")[0]["name"] == "flows"
        query = "flow id level at"
        rows = [("public", t, c, None, None) for t, cols in tables.items() for c in [None, *cols]]
        result = _search(db, query)
        assert result == idx.rank_objects(rows, query, idx.tokens(query, 32), 5)
        assert result[0]["table_name"] == "sensor"
        hit = next(r for r in result if r["name"] == "sensor.flow_id")
        assert set(hit["related_columns"]) == {"level", "at"}


def test_frequent_exact_lookup_matches_full_ranking():
    tables = {f"t{i}": ["ＩＤ", "user_id", "id"] for i in range(80)}
    tables["id"] = []
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, tables)
        rows = [("public", t, c, None, None) for t, cols in tables.items() for c in [None, *cols]]
        assert _search(db, "id") == idx.rank_objects(rows, "id", ("id",), 5)


def _measure(search, cases):
    times = []
    ranks = []
    for query, target in cases:
        start = perf_counter()
        result = search(query)
        times.append((perf_counter() - start) * 1000)
        ranks.append(next((i for i, name in enumerate(result) if name == target), 99))
    print(f"top1={ranks.count(0)} top5={sum(i < 5 for i in ranks)} "
          f"median={median(times):.2f}ms p95={sorted(times)[75]:.2f}ms")


def _alternatives(db, tables):
    # Optional local research only. Neither the product nor pytest imports sklearn.
    from sklearn.feature_extraction.text import TfidfVectorizer

    names = sorted(tables)
    documents = [" ".join([t, *tables[t]]) for t in names]
    db.execute("CREATE VIRTUAL TABLE bm USING fts5(name UNINDEXED, body, tokenize=\"unicode61 tokenchars '_'\")")
    db.executemany("INSERT INTO bm VALUES (?,?)", zip(names, documents))
    db.execute("CREATE VIRTUAL TABLE parts USING fts5(name UNINDEXED, body)")
    db.executemany("INSERT INTO parts VALUES (?,?)", zip(names, documents))

    def bm25(query):
        expression = " OR ".join(f'"{word}"' for word in query.split())
        return [row[0] for row in db.execute(
            "SELECT name FROM bm WHERE bm MATCH ? ORDER BY rank,name LIMIT 5", (expression,))]

    def split_bm25(query):
        expression = " OR ".join(f'"{word}"' for word in query.replace("_", " ").split())
        return [row[0] for row in db.execute(
            "SELECT name FROM parts WHERE parts MATCH ? ORDER BY rank,name LIMIT 5", (expression,))]

    vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
    corpus = vectorizer.fit_transform(documents)

    def cosine(query):
        scores = (corpus @ vectorizer.transform([query]).T).toarray().ravel()
        return [names[i] for i in (-scores).argsort(kind="stable")[:5] if scores[i] > 0]

    return {"bm25": bm25, "split-bm25": split_bm25, "tfidf": cosine}


def _experiment(ddl, compare=False):
    # Only read simple unquoted identifiers in the pinned PostgreSQL dump.
    # Never execute the downloaded SQL or require network access under pytest.
    tables = {t: re.findall(r"^    ([a-z][a-z_0-9]*) ", body, re.M)
              for t, body in re.findall(r"^CREATE TABLE ([a-z_0-9]+) \(\n(.*?)^\)", ddl, re.M | re.S)}
    freq = Counter(c for cols in tables.values() for c in cols)
    print(len(tables), sum(freq.values()))
    pairs = defaultdict(set)
    for table, cols in tables.items():
        for pair in combinations(sorted(c for c in cols if freq[c] >= 3), 2):
            pairs[pair].add(table)
    swaps = []
    for t in sorted(tables):
        i = len(t) // 2
        if len(t) >= 9 and t[i] != t[i-1] and "_" not in t[i-1:i+1]:
            typo = t[:i-1] + t[i] + t[i-1] + t[i+1:]
            if typo not in tables and typo not in freq:
                swaps.append((typo, t))
    rng = Random(42)
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, tables)
        for q in ("id", "project_id"):
            times = []
            for _ in range(20):
                start = perf_counter()
                _search(db, q)
                times.append((perf_counter() - start) * 1000)
            print(q, f"{median(times):.2f}ms")
        groups = {
            "co-occurrence": rng.sample([(" ".join(pair), next(iter(ts)))
                                         for pair, ts in sorted(pairs.items()) if len(ts) == 1], 80),
            "swaps": rng.sample(swaps, 80),
            "reordered words": rng.sample([(" ".join(reversed(t.split("_"))), t)
                                           for t in sorted(tables) if t.count("_") >= 2], 80),
        }
        methods = {"catalog": lambda q: [hit["table_name"] for hit in _search(db, q)]}
        if compare:
            methods.update(_alternatives(db, tables))
        for group, cases in groups.items():
            for method, search in methods.items():
                print(group, method, end=" ")
                _measure(search, cases)


if __name__ == "__main__":
    import sys
    _experiment(Path(sys.argv[1]).read_text(encoding="utf8"), "--compare" in sys.argv)
