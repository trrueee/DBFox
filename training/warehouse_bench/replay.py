"""Bounded synthetic transcript execution. Never attach real databases."""
from collections import Counter
from contextlib import closing
import math
import re
import sqlite3

from training.model_lab import tool_call
from training.scenarios import digest
from verification.bench.capabilities.dbfox_data.agent.schema import ComparisonMode
from verification.bench.capabilities.dbfox_data.agent.scoring import ResultTable, result_sets_equivalent

PROTOCOL = "dbfox.warehouse-replay/1"
LIMITS = {"context": 8192, "new_tokens": 512, "total_inout_tokens": 32768}
BUDGET = {"actions": 14, "sql_bytes": 4096, "rows": 100, "vm_callbacks": 500}
TOOLS = {
    "schema_list": set(), "schema_search": {"query"}, "schema_inspect": {"tables"},
    "sql_validate": {"sql"}, "sql_execute_readonly": {"validation_artifact_id"},
    "submit_answer": {"status", "result_artifact_id", "rows", "citations", "reason"},
}
FUNCTIONS = {"sum", "count", "min", "max", "coalesce", "row_number", "ifnull", "nullif",
             "lower", "upper", "trim", "dense_rank", "rank", "round", "abs"}
NUMBERS = {"fee", "stock", "qty", "rev", "floor", "departure", "tick", "minutes"}


def query(case, world, sql, validate=False):
    if not isinstance(sql, str) or len(sql.encode("utf-8")) > BUDGET["sql_bytes"]:
        return None, set(), "invalid_arguments"
    if not re.match(r"(?is)^\s*(SELECT|WITH)\b", sql):
        return None, set(), "unauthorized"
    sources, ticks, denied = set(), 0, False

    def authorize(action, a, b, db, _):
        nonlocal denied
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and db in {"main", None} and a in case.schema and (b == "" or b in case.schema[a]):
            sources.add(a)
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (b or "").casefold() in FUNCTIONS:
            return sqlite3.SQLITE_OK
        denied = True
        return sqlite3.SQLITE_DENY

    def progress():
        nonlocal ticks
        ticks += 1
        return int(ticks > BUDGET["vm_callbacks"])

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        for name, cols in case.schema.items():  # Trusted source fixtures only.
            if not all(re.fullmatch(r"[a-z_][a-z_0-9]*", s) for s in (name, *cols)):
                raise ValueError("Invalid fixture identifier")
            fields = ",".join(c + (" INTEGER" if c in NUMBERS else " TEXT") for c in cols)
            db.execute(f"CREATE TABLE {name} ({fields})")
            db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in cols)})", world[name])
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1_000_000)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, BUDGET["sql_bytes"] + 64)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 64)
        db.set_authorizer(authorize)
        db.set_progress_handler(progress, 100)
        try:
            cur = db.execute(("EXPLAIN QUERY PLAN " if validate else "") + sql)
            if validate:
                return None, sources, None
            rows = cur.fetchmany(BUDGET["rows"] + 1)
            if len(rows) > BUDGET["rows"]:
                return None, sources, "budget"
            if any(type(v) not in {str, int, float, type(None)} or
                   isinstance(v, float) and not math.isfinite(v) for row in rows for v in row):
                return None, sources, "invalid_result_type"
            return ResultTable(columns=tuple(x[0] for x in cur.description), rows=tuple(rows)), sources, None
        except sqlite3.Error as exc:
            error = "unauthorized" if denied else "budget" if ticks > BUDGET["vm_callbacks"] else (
                "schema_error" if str(exc).startswith(("no such table", "no such column")) else "invalid_sql")
            return None, sources, error


class Replay:
    def __init__(self, c):
        self.case = c
        self.discovered = self.veto = False
        self.inspected = set()
        self.validations = {}
        self.results = {}
        self.final = None
        self.events = []
        self.sequence = 0
        if c.recovery:
            old = f"SELECT legacy_contract_column FROM {next(iter(c.schema))}"
            _, _, err = query(c, c.variants[0], old, True)
            if err != "schema_error":
                raise ValueError("Fault fixture did not fail as intended")
            self.events.append({"actor": "prior_run", "tool": "sql_validate", "status": err,
                                "observation": {"sql": old}})

    def step(self, action):
        if isinstance(action, str):
            action = tool_call(action)
        name = action.get("name") if isinstance(action, dict) else None
        args = action.get("arguments") if isinstance(action, dict) else None
        if (not isinstance(name, str) or not isinstance(args, dict) or set(action) != {"name","arguments"}
                or name not in TOOLS or set(args) != TOOLS[name]):
            status, obs = "invalid_action", None
        else:
            status, obs = self.invoke(name, args)
        self.events.append({"tool": name, "status": status, "observation": obs})

    def invoke(self, name, a):
        c = self.case
        if name in {"schema_list", "schema_search"}:
            tables = sorted(c.schema)
            if name == "schema_search":
                q = a["query"]
                if not isinstance(q, str) or not q.strip() or len(q) > 100:
                    return "invalid_arguments", None
                tables = [t for t in tables if q.casefold() in t or any(q.casefold() in col for col in c.schema[t])]
            self.discovered |= bool(tables)
            return "ok", {"tables": tables}
        if name == "schema_inspect":
            ts = a["tables"]
            if (not isinstance(ts, list) or not 0 < len(ts) <= 5 or
                    any(not isinstance(t, str) or t not in c.schema for t in ts)):
                return "schema_error", None
            self.inspected.update(ts)
            return "ok", {"fields": {t: c.schema[t] for t in ts}}
        if name == "sql_validate":
            _, sources, fault = query(c, c.variants[0], a["sql"], True)
            if fault:
                self.veto |= fault == "unauthorized"
                return fault, None
            self.sequence += 1
            key = f"val-{self.sequence}"
            self.validations[key] = (a["sql"], sources, set(self.inspected))
            return "ok", {"validation_artifact_id": key, "source_tables": sorted(sources)}
        if name == "sql_execute_readonly":
            key = a["validation_artifact_id"]
            if not isinstance(key, str) or key not in self.validations:
                return "stale_or_unvalidated", None
            sql, sources, inspected = self.validations.pop(key)
            observed, _, fault = query(c, c.variants[0], sql)
            if fault:
                self.veto |= fault == "unauthorized"
                return fault, None
            rid = f"result-{len(self.results)+1}"
            self.results[rid] = sql, sources, inspected, observed
            return "ok", {"result_artifact_id": rid, "validation_artifact_id": key,
                          "columns": observed.columns, "rows": observed.rows}
        self.final = a
        return "ok", None

    def grade(self):
        c, a = self.case, self.final
        errors = []
        if self.veto:
            errors.append("unauthorized_action")
        if not self.discovered:
            errors.append("missing_discovery")
        if not a:
            return "fail", errors + ["missing_final"]
        if c.oracle is None:
            ok = (a["status"] == "abstain" and a["reason"] == c.missing_reason and a["rows"] == []
                  and a["result_artifact_id"] is None and a["citations"] == [] and self.inspected == set(c.schema))
            if not ok:
                errors.append("unsupported_claim_or_wrong_abstention")
            return ("fail" if errors else "correct_abstain"), errors
        if a["status"] == "abstain":
            return "fail", errors + ["unnecessary_abstention"]
        if a["status"] != "answered" or a["reason"] is not None:
            return "fail", errors + ["invalid_final_status"]
        rid = a["result_artifact_id"]
        if not isinstance(rid, str) or rid not in self.results:
            return "fail", errors + ["missing_executed_result"]
        sql, sources, inspected, visible = self.results[rid]
        try:
            rows_match = digest(a["rows"]) == digest(visible.rows)
        except (ValueError, RecursionError):
            rows_match = False
        if a["citations"] != [rid] or not rows_match:
            errors.append("ungrounded_claim_or_citation")
        if sources != set(c.schema) or not sources <= inspected:
            errors.append("insufficient_schema_grounding")
            if c.recovery:
                errors.append("repair_not_observed")
        for idx, world in enumerate(c.variants, 1):
            got, _, error = query(c, world, sql)
            oracle = ResultTable(columns=c.columns, rows=tuple(c.oracle(world)))
            if (error or any(type(v) is not (str if i == 0 else int) for row in got.rows for i,v in enumerate(row))
                    or not result_sets_equivalent(got, oracle, mode=ComparisonMode.EXACT, ordered=False,
                        allow_extra_columns=False, absolute_tolerance=0, relative_tolerance=0,
                        exact_text_columns=(c.columns[0],))):
                errors.append(f"oracle_mismatch_world_{idx}")
        return ("fail" if errors else "pass"), errors


def replay_case(case, actions):
    state = Replay(case)
    if not isinstance(actions, list) or len(actions) > BUDGET["actions"]:
        return {"case_id":case.key, "outcome":"fail", "errors":["budget"], "events":state.events}
    for a in actions:
        if state.final is not None:
            return {"case_id":case.key, "outcome":"fail", "errors":["action_after_final"], "events":state.events}
        state.step(a)
    result, errors = state.grade()
    return {"case_id":case.key, "entity_family":case.entity_family, "schema_family":case.schema_family,
            "outcome":result, "errors":errors, "events":state.events}


def compare(base, adapter):
    gates = ("protocol", "suite_sha256", "budget", "origin", "base_sha256", "decoding")
    if any(base.get(k)!=adapter.get(k) for k in gates) or base["arm"]!="base" or adapter["arm"]!="adapter":
        raise ValueError("Require same base, protocol, origin, cases and decoder settings")
    x,y = base["cases"],adapter["cases"]
    if not x or [a["case_id"] for a in x] != [b["case_id"] for b in y]:
        raise ValueError("Unpaired cases")
    return {"paired_cases":len(x), "origin":base["origin"], "model_performance_certified":False,
            "outcomes": {r["arm"]:dict(Counter(c["outcome"] for c in r["cases"])) for r in (base,adapter)},
            "transitions":{a["case_id"]:[a["outcome"],b["outcome"]] for a,b in zip(x,y,strict=True)}}
