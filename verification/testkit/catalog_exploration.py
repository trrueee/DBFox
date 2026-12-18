"""Offline probes of lexical discovery from questions, not a model benchmark."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
from itertools import zip_longest
import json
from pathlib import Path
import re
import sqlite3

from verification.tests.system.test_catalog_retrieval import _index, idx


# Each target set describes one route to investigate, not an exhaustive relevance judgment.
# Human probes are fixed before running. They are not machine translations.
MUSIC = [
    ("畅销歌曲是不是也更常被收进歌单？", "Do best selling songs appear in more playlists?",
     ("sales", "song", "playlist"), {"InvoiceLine", "PlaylistTrack"}),
    ("不同客服负责的买家，复购表现有何差异？", "How does repeat business vary by support representative?",
     ("support", "buyer", "purchase"), {"Customer", "Employee", "Invoice"}),
    ("哪些音乐风格的作品通常更长？", "Which musical styles tend to have longer recordings?",
     ("genre", "duration", "recording"), {"Genre", "Track"}),
    ("哪些乐队发行的唱片最多？", "Which bands released the most records?",
     ("performer", "album"), {"Album", "Artist"}),
    ("哪些音频格式更占存储空间？", "Which audio formats take up more space?",
     ("audio", "format", "size"), {"Track", "MediaType"}),
]
ENGINEERING = [
    ("生产发布失败集中在哪些环境？", "Where are failed production deployments concentrated?",
     ("deployment", "environment"), {"deployments", "environments"}),
    ("从提出代码改动到有人同意，通常要等多久？", "How long do authors wait for reviewers to sign off changes?",
     ("code review", "approval", "merge request"), {"merge_requests", "approvals"}),
    ("哪些工单消耗了团队最多工时？", "Which tickets consumed the most staff hours?",
     ("work item", "time spent", "effort"), {"issues", "timelogs"}),
    ("哪些自动化任务拖慢了交付流水线？", "Which jobs hold up delivery pipelines?",
     ("job", "build", "pipeline"), {"p_ci_builds", "p_ci_pipelines"}),
    ("哪些安全隐患迟迟未修复？", "Which security findings have stayed unresolved the longest?",
     ("security", "vulnerability", "resolution"), {"vulnerabilities"}),
]


# Frozen model output, aligned to MUSIC then ENGINEERING. The prompt saw only
# Chinese questions. Never install these probes as product synonyms.
BLIND = [
    ("hit_songs", "playlists"), ("customer_id", "repurchase_rate"),
    ("music_genre", "duration_ms"), ("band_name", "album_count"),
    ("audio_format", "storage_size_bytes"), ("release_environment", "deploy_failure_count"),
    ("code_change_duration_hours", "approval_status"), ("ticket_id", "hours_resolved"),
    ("automated_task_duration_minutes", "pipeline_stage_time"), ("security_vulnerability_id", "days_open"),
]


def retrieve(db, queries, broad):
    results = []
    for q in queries:
        words = idx.tokens(q, idx.MAX_CATALOG_TOKENS, distinct_tables=broad)
        results.append(idx.rank(db, "git", q, words, 5, distinct_tables=broad))
    hits = {}
    for group in zip_longest(*results):
        for item in group:
            if item and len(hits) < 5:
                key = item["table_name"] if broad else item["name"]
                hits[key] = item["table_name"]
    return hits


def measure(tables, cases, generated):
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, tables)
        print("tables", len(tables), "columns", sum(map(len, tables.values())))
        summary = Counter()
        for (question, english, probes, target), blind in zip(cases, generated, strict=True):
            if not target.issubset(tables):
                raise ValueError(target - tables.keys())
            summary["targets"] += len(target)
            for kind, queries in [("zh", [question]), ("en", [english]), ("probes", probes),
                                  ("tables", probes), ("blind", blind), ("blind_tables", blind)]:
                # Retain at most five distinct objects, interleaving per-probe rankings.
                hits = retrieve(db, queries, kind in ("tables", "blind_tables"))
                found = target.intersection(hits.values())
                summary[kind + "_covered"] += len(found)
                summary[kind + "_complete"] += int(found == target)
                summary[kind + "_empty"] += int(not hits)
                print(json.dumps(dict(task=question, queries=queries, top=list(hits),
                                      missing=sorted(target-found)), ensure_ascii=False))
        print(json.dumps(summary, sort_keys=True))


def pinned(name, expected):
    path = Path(".dbfox", name).resolve(strict=True)
    if sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Unexpected snapshot: {name}")
    return path


def snapshots():
    music = pinned("catalog-chinook.sqlite", "7651ba378ac2fcd0dfc3c66fb101f7a7eed3ba39a612ec642b96e20702061f15")
    with closing(sqlite3.connect(music.as_uri() + "?mode=ro", uri=True)) as src:
        tables = {t: [c for c, in src.execute("SELECT name FROM pragma_table_info(?)", (t,))]
                  for t, in src.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        yield tables, MUSIC
        print("original lines, joined rows, distinct lines", src.execute("""
            SELECT (SELECT count(*) FROM InvoiceLine), count(*), count(DISTINCT l.InvoiceLineId)
            FROM InvoiceLine l JOIN PlaylistTrack p USING(TrackId)
        """).fetchone())
    git = pinned("catalog-pinned.sql", "28d2c4b432cb0ff926ed99da13c981a7a99be5ac081ff9928bb69d61749e1ebb")
    # Only read simple identifiers in the pinned schema. Never execute external SQL.
    ddl = git.read_text(encoding="utf8")
    yield ({t: re.findall(r"^    ([a-z][a-z_0-9]*) ", body, re.M)
             for t, body in re.findall(r"^CREATE TABLE ([a-z_0-9]+) \(\n(.*?)^\)", ddl, re.M | re.S)},
            ENGINEERING)


if __name__ == "__main__":
    for (tables, cases), generated in zip(snapshots(), (BLIND[:len(MUSIC)], BLIND[len(MUSIC):]), strict=True):
        measure(tables, cases, generated)
