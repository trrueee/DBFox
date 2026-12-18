"""Exercise real Pi codemode with a scripted Responses server and a fresh DBFox profile.

Run from the repository root with python -m verification.testkit.pi_data_codemode.
No external model or credentials are required.
Pass --uci (retail) or --visits for local CC BY 4.0 sources described in data_discovery_baseline.
Pass --survey to explore the same source without any known table or column names.
"""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from secrets import token_hex
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from verification.testkit.pi_chat_smoke import events, settled


# These are tool searches, not schema queries. Keep the expected result out of the script.
TOOL_QUERIES = {
    "查找字段": "schema_search",
    "浏览数据表": "schema_list",
    "检查数据库对象": "schema_inspect",
    "执行只读查询": "sql_execute_readonly",
    "验证 SQL": "sql_validate",
    "跨来源查找": "schema_discover",
    "刷新目录": "catalog_refresh",
    "查看查询结果": "result_inspect",
    "结果分布": "result_profile",
    "保存快照": "dataset_materialize",
    "绑定输入": "dataset_compose",
}


def directory_code():
    return """
const namespace = "dbfox.data";
const local = name => name?.split("__").pop();
const index = await describeNamespace(namespace);
const search = async query => local((await searchTools(query, {namespace,limit:1}))[0]?.name);
const hits = await Promise.all(%s.map(search));
const resources = [], kinds = ["dbfox.data.database"];
let cursor;
do {
    const page = await tools.project_resource_search({kinds, limit:1, ...(cursor ? {cursor} : {})});
    if (page.status !== "succeeded") break;
    resources.push(...page.facts.resources);
    cursor = page.facts.next_cursor;
} while (cursor);
const invalid = await tools.project_resource_search({cursor:"invalid"});
const lookup = (await searchTools("schema_list", {namespace})).find(t => local(t.name) === "schema_list");
const pages = lookup ? await Promise.all([...resources.map(r => r.id), "not_admitted"].map(
    database_id => tools[lookup.name]({database_id})
)) : [];
const tables = pages.filter(p => p.status === "succeeded").flatMap(p => p.facts.tables.map(t => t.table_name));
const errors = [invalid,...pages].filter(p => p.error_code).map(p => p.error_code);
return {hits, available:index.tools.map(local), sources:resources.length, tables, errors};
""" % json.dumps(list(TOOL_QUERIES))


def discovery_code(names, database_id):
    return f"""
const database_id = {json.dumps(database_id)};
const hits = (await tools[{json.dumps(names['schema_search'])}]({{
    database_id, queries: ["net_cents"]
}})).facts.candidates;
const selected = hits.find(hit => hit.column_name === "net_cents");
const info = (await tools[{json.dumps(names['schema_inspect'])}]({{
    database_id, targets: [[selected.schema_name, selected.table_name, selected.column_name].filter(Boolean).join(".")]
}})).facts.inspections[0].details;
text({{table:info.table, field:info.name}});
"""


def profile_code(names, database_id, fields):
    return f"""
const database_id = {json.dumps(database_id)};
const tool = async (name, parameters) => {{
    const obs = await tools[name]({{database_id, ...parameters}});
    if (obs.status !== "succeeded") throw Error(name + ": " + obs.error_code);
    return obs.facts;
}};
const fields = {json.dumps(fields)};
async function measure(request) {{
    const validation = await tool({json.dumps(names['sql_validate'])}, request);
    if (!validation.can_execute || validation.requires_confirmation) throw Error("Profile not executable");
    const result = await tool({json.dumps(names['sql_execute_readonly'])}, {{
        validation_artifact_id:validation.validation_artifact_id
    }});
    return {{row:result.rows[0], artifact:result.artifact_id}};
}}
if (!fields) {{
    const page = await tool({json.dumps(names['schema_list'])}, {{limit:4}});
    if (page.has_more) throw Error("Survey limited to four tables");
    const queries = page.tables.map(t => t.qualified_name);
    const graph = await tool({json.dumps(names['schema_search'])}, {{queries, limit_per_query:1}});
    const links = [];
    for (const path of graph.join_paths) {{
        if (path.steps.length !== 1) continue;
        const step = path.steps[0];
        const side = (name, index) => ({{table:name.filter(Boolean).join("."),
            columns:step.columns.map(pair => pair[index])}});
        const {{row, artifact}} = await measure({{profile:{{left:side(step.from,0), right:side(step.to,1)}}}});
        links.push({{candidate:step, evidence:path.evidence, artifact,
                    left:Number(row.left_rows), right:Number(row.right_rows),
                    unmatched:[Number(row.left_unmatched_rows),Number(row.right_unmatched_rows)],
                    joined:Number(row.inner_rows),
                    multiplicity:[Number(row.left_max_multiplicity),Number(row.right_max_multiplicity)]}});
    }}
    text({{links}});
}} else {{
const graph = await tool({json.dumps(names['schema_search'])}, {{queries:fields}});
const tables = fields.map(field => {{
    const owners = graph.table_context.filter(t => t.matched_columns.includes(field));
    if (owners.length !== 1) throw Error("Ambiguous field: " + field);
    return owners[0].table_name;
}});
const paths = graph.join_paths.filter(p => !p.verified && p.evidence === "same_name_type"
    && p.steps.length === 1).map(p => p.steps[0]).filter(s => {{
        const pair = [s.from[1], s.to[1]];
        return tables.every(table => pair.includes(table));
    }});
if (paths.length !== 1) throw Error("No unambiguous candidate");
const draft = graph.sql_validate_input;
if (!draft || draft.database_id !== database_id) throw Error("Missing scoped candidate");
const [left,right] = paths[0].from[1] === tables[0] ? ["left","right"] : ["right","left"];
const {{row, artifact}} = await measure(draft);
text({{tables, left:draft.profile[left].columns, right:draft.profile[right].columns,
      leftRows:Number(row[left+"_rows"]), rightRows:Number(row[right+"_rows"]),
      leftKeys:Number(row[left+"_distinct_keys"]), rightKeys:Number(row[right+"_distinct_keys"]),
      joined:Number(row.inner_rows), maxRight:Number(row[right+"_max_multiplicity"]),
      factor:Number(row.inner_rows) / Number(row[left+"_matched_rows"]), artifact}});
}}
"""


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        env = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        env.requests.append(body)
        n = len(env.requests)
        if n == 1:
            names = {tool["name"].split("__")[-1]: tool["name"] for tool in body["tools"]}
            script = (profile_code(names, env.database_id, None if env.survey else env.fields) if env.uci
                      else discovery_code(names, env.database_id))
            stream = events(n, names["codemode"], {"code": script}, False)
        elif n == 2:
            outputs = [item["output"] for item in body["input"] if item.get("type") == "function_call_output"]
            env.outputs = outputs
            if env.uci and len(outputs) == 1 and "Script completed" in outputs[0]:
                summary = json.loads(outputs[0][outputs[0].index("{"):])
                env.summary = summary
                if env.survey:
                    parts = [{"text": f"候选键 {link['candidate']['columns']} 两端最大重复数为 "
                              f"{link['multiplicity']}，内连接产生 {link['joined']} 行。业务含义待核对。",
                              "citations": [link["artifact"]]} for link in summary["links"]]
                else:
                    answer = (f"每个匹配的左表行平均对应 {summary['factor']:.2f} 个右表行。"
                              f"右表单键最多 {summary['maxRight']} 行。")
                    parts = [{"text": answer, "citations": [summary["artifact"]]}]
                stream = events(n, "submit_answer", {"parts": parts}, False)
            else:
                stream = events(n, None, {}, False, text="已检查元数据。")
        elif n == 3 and env.survey:
            names = {tool["name"].split("__")[-1]: tool["name"] for tool in body["tools"]}
            assert "schema_discover" not in names
            stream = events(n, names["tool_search"], {"query": "schema_discover", "limit": 1}, False)
        elif n == 4 and env.survey:
            names = {tool["name"].split("__")[-1]: tool["name"] for tool in body["tools"]}
            stream = events(n, names["schema_discover"], {
                "database_ids": [env.database_id, env.external_id], "queries": ["invoice_id", "invoiceId"],
            }, False)
        elif n == 5 and env.survey:
            env.cross = [i["output"] for i in body["input"] if i.get("type") == "function_call_output"][-1]
            stream = events(n, None, {}, False, text="跨来源关联需进一步核对。")
        elif n == 6 and env.survey:
            names = {tool["name"].split("__")[-1]: tool["name"] for tool in body["tools"]}
            assert "schema_discover" in names, "Pi should restore the tool activated on this branch"
            assert "dataset_compose" not in names and "dataset_materialize" not in names
            script = f"""
if (ALL_TOOLS.some(t => t.name.endsWith("__workbook_prepare") || ["bash","write","submit_answer"].includes(t.name)))
    throw Error("Unexpected Codemode capability");
const find = async name => (await searchTools(name)).find(t => t.name.endsWith("__" + name)).name;
const capture = await find("dataset_materialize"), compose = await find("dataset_compose");
const call = async (name, args) => {{
    const obs = await tools[name](args);
    if (obs.status !== 'succeeded') throw Error(name + " " + obs.error_code);
    return obs.facts;
}};
const database_ids = [];
for (const [database_id, sql] of {json.dumps(env.windows)}) {{
    const {{validation_artifact_id}} = await call({json.dumps(names["sql_validate"])}, {{database_id, sql}});
    const result = await call({json.dumps(names["sql_execute_readonly"])}, {{database_id, validation_artifact_id}});
    const snapshot = await call(capture, {{result_artifact_id:result.artifact_id}});
    database_ids.push(snapshot.database_id);
}}
const {{database_id}} = await call(compose, {{
    database_ids, left_columns:["invoice_id"], right_columns:["invoiceId"]
}});
const {{validation_artifact_id}} = await call({json.dumps(names["sql_validate"])}, {{database_id, prepared:true}});
const result = await call({json.dumps(names["sql_execute_readonly"])}, {{database_id, validation_artifact_id}});
text({{row:result.rows[0], artifact:result.artifact_id}});
"""
            stream = events(n, names["codemode"], {"code": script}, False)
        elif n == 7 and env.survey:
            env.measured = [i["output"] for i in body["input"] if i.get("type") == "function_call_output"][-1]
            if "Script completed" in env.measured:
                summary = json.loads(env.measured[env.measured.index("{"):])
                stream = events(n, "submit_answer", {"parts": [{
                    "text": f"两个窗口的内连接产生 {summary['row']['inner_rows']} 行，不能外推至总体。",
                    "citations": [summary["artifact"]],
                }]}, False)
            else:
                stream = events(n, None, {}, False, text="未完成。")
        elif not env.uci and n == 3:
            stream = events(n, "codemode", {"code": directory_code()}, False)
        elif not env.uci and n == 4:
            env.directory = [i["output"] for i in body["input"] if i.get("type") == "function_call_output"][-1]
            stream = events(n, "tool_search", {"query": "结果分布", "limit": 1}, False)
        elif not env.uci and n == 5:
            # Pi cancels calls the script abandons. Only an already dispatched read can settle.
            script = """
for (let i=0; i<3; i++) void tools.project_resource_search({query:"abandoned-" + i});
return "stopped";
"""
            stream = events(n, "codemode", {"code": script}, False)
        elif not env.uci and n == 6:
            stream = events(n, None, {}, False, text="已核对目录。")
        else:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in stream:
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")


def verify(root, server):
    os.environ.update(DBFOX_RUNTIME_DIR=str(root / "runtime"), DBFOX_PRODUCT_RUNTIME="1",
                      DBFOX_DATABASE_URL="", DBFOX_ENGINE_TOKEN=token_hex(32))
    from engine import main
    from engine.db import SessionLocal
    from engine.models import AgentObservationRecord, AgentToolInvocation, AgentTurn

    server.requests, server.outputs = [], []
    table = "ledger_" + token_hex(5)
    marker = "unused_" + token_hex(4)
    source = root / "catalog.sqlite"
    if server.uci:
        from verification.testkit.data_discovery_baseline import build_source, driver_profile
        build_source(source)
        with closing(sqlite3.connect(source)) as db:
            for name in ("invoices", "line_items", "sessions", "engagement"):
                    renamed = "t_" + token_hex(6)
                    if name == "invoices":
                        invoices = renamed
                    db.execute(f'ALTER TABLE "{name}" RENAME TO "{renamed}"')
        reference = driver_profile(source, server.fields)
        if server.survey:
            references = [reference, driver_profile(source, ("purchased", "product_pages"))]
    else:
        columns = ", ".join(f"{marker}_{i} TEXT" for i in range(520))
        with closing(sqlite3.connect(source)) as db:
            db.executescript(f"""
                CREATE TABLE orders(id INTEGER PRIMARY KEY, gross_cents INTEGER);
                CREATE TABLE {table}(order_id INTEGER REFERENCES orders(id), {columns}, net_cents INTEGER);
            """)
    profile = SimpleNamespace(model_name="fixture:local", model_digest="a"*64,
                              context_length=32768, output_token_limit=4096)
    local = SimpleNamespace(configured=True, loaded_context=None, capabilities=None,
                            require_profile=lambda: profile, close=lambda: None,
                            endpoint=lambda: SimpleNamespace(api_base=f"http://127.0.0.1:{server.server_port}/v1"))
    with patch.object(main, "ManagedLocalModel", return_value=local), TestClient(
        main.app, headers={"X-Local-Token": main.LOCAL_SECURE_TOKEN}
    ) as client:
        def post(path, **data):
            return client.post("/api/v1/" + path, json=data).raise_for_status().json()

        project = post("projects", name="codemode", idempotency_key="codemode-test")["id"]
        prefix = "dlcs/dbfox.data/operations/"
        profile_data = post(prefix + f"profiles.create?project_id={project}", name="Sales",
                            provider="sqlite", environment="test", is_read_only=True,
                            initial_database_name=str(source), initial_database_display_name="Sales")
        server.database_id = profile_data["databases"][0]["id"]
        post(prefix + f"catalog.refresh?project_id={project}", database_id=server.database_id)
        session = post("conversations", project_id=project, resource_intents=[
            {"kind": "dbfox.data.database", "id": server.database_id}
        ])["session"]["id"]
        path = "conversations/" + session
        question = (f"请检查 {server.fields[0]} 与 {server.fields[1]} 所在表的连接粒度与放大倍数。"
                    if server.uci else "请定位存储净额的字段，不取业务行。")
        if server.survey:
            question = "初次接手这个库。哪些表可能相关，组合时哪里会重复计数？请找依据并保留不确定性。"
        rid = post(path + "/inputs", content=question, idempotency_key="discover")["run_id"]
        run = settled(client, "/api/v1/" + path, rid)
        assert len(server.outputs) == 1, (run["status"], len(server.requests), server.outputs)
        output, = server.outputs
        if server.survey:
            assert hasattr(server, "summary"), output[:500]
            links = server.summary["links"]
            assert len(links) == len(references)
            for ref in references:
                assert all(t not in json.dumps(server.requests[0]) for t in ref["tables"] + ref["left"])
                link, = [x for x in links if x["candidate"]["columns"] == [ref["left"] + ref["right"]]]
                step = link["candidate"]
                assert {step["from"][1], step["to"][1]} == set(ref["tables"])
                assert link["evidence"] == "same_name_type" and link["unmatched"] == [0, 0]
                assert link["joined"] == ref["joined"]
                assert sorted(link["multiplicity"]) == [1, ref["maxRight"]]
                assert sorted([link["left"], link["right"]]) == sorted([ref["leftRows"], ref["rightRows"]])
            evidence = client.get(f"/api/v1/{path}/runs/{rid}/evidence").raise_for_status().json()
            assert {item["artifact_id"] for item in evidence} == {x["artifact"] for x in links}
            marker = "left_duplicate_rows"
            expected = {"schema_list", "schema_search", "sql_validate", "sql_execute_readonly"}
        elif server.uci:
            assert hasattr(server, "summary"), output[:500]
            summary = server.summary
            assert {k: v for k, v in summary.items() if k != "artifact"} == reference
            assert all(t not in json.dumps(server.requests[0]) for t in reference["tables"])
            # Independent DuckDB Parquet scans in data_discovery_baseline.
            assert (summary["leftKeys"], summary["joined"], summary["maxRight"]) == (
                (12330, 12330, 1) if server.visits else (25900, 541909, 1114))
            evidence = client.get(f"/api/v1/{path}/runs/{rid}/evidence").raise_for_status().json()
            assert [item["artifact_id"] for item in evidence] == [summary["artifact"]]
            marker = "left_duplicate_rows"
            expected = {"schema_search", "sql_validate", "sql_execute_readonly"}
        else:
            assert table in output and "net_cents" in output, output[:500]
            assert table not in json.dumps(server.requests[0])
            expected = {"schema_search", "schema_inspect"}
        assert run["status"] == "completed" and len(server.requests) == 2, run["status"]
        assert marker not in json.dumps(server.requests)
        with SessionLocal() as db:
            calls = db.query(AgentToolInvocation).filter_by(run_id=rid).all()
            nested = [c for c in calls if c.tool_name != "submit_answer"]
            assert {c.tool_name.split("__")[-1] for c in nested} == expected
            assert len(nested) == (6 if server.survey else len(expected)) and len({c.turn_id for c in nested}) == 1
            assert all(c.status == "succeeded" for c in calls)
            observations = db.query(AgentObservationRecord).filter_by(run_id=rid).all()
            raw = "".join(o.model_output_json for o in observations if o.turn_id == nested[0].turn_id)
            if server.uci:
                assert marker in raw
            else:
                assert marker not in raw and "matched_fields" in raw
            assert len(output) < len(raw)
            turns = db.query(AgentTurn).filter_by(run_id=rid).all()
            assert all(marker not in t.pi_entries_json for t in turns)
        if server.survey:
            print("Blind survey agreement:", sorted(x["joined"] for x in links))
        elif server.uci:
            print(f"UCI sqlite3 agreement: {server.fields}, {summary['leftRows']} + "
                  f"{summary['rightRows']} rows, {summary['factor']:.3f}x.")
        print(f"PASS: {len(nested)} nested calls in one Pi turn, {len(raw)} observation chars, "
              f"{len(output)} chars returned to the model.")
        if not server.uci:
            second = root / "registry.sqlite"
            with closing(sqlite3.connect(second)) as db:
                db.execute("CREATE TABLE sites(site_number INTEGER PRIMARY KEY, label TEXT)")
            other = post(prefix + f"profiles.create?project_id={project}", name="Registry",
                         provider="sqlite", environment="test", is_read_only=True,
                         initial_database_name=str(second), initial_database_display_name="Registry")
            post(prefix + f"catalog.refresh?project_id={project}", database_id=other["databases"][0]["id"])
            rid = post(path + "/inputs", content="比较项目内的数据库目录。", idempotency_key="directory")["run_id"]
            run = settled(client, "/api/v1/" + path, rid)
            assert run["status"] == "completed" and len(server.requests) == 6, run["status"]
            assert "Script completed" in server.directory, server.directory[:500]
            report = json.loads(server.directory[server.directory.index("{"):])
            expected = list(TOOL_QUERIES.values())
            matched = sum(x == y for x, y in zip(report["hits"], expected, strict=True))
            before, after = (request["tools"] for request in (server.requests[2], server.requests[4]))
            loaded = {t["name"].split("__")[-1] for t in after} - {t["name"].split("__")[-1] for t in before}
            with SessionLocal() as db:
                calls = db.query(AgentToolInvocation).filter_by(run_id=rid).all()
                abandoned = sum("abandoned-" in c.input_json for c in calls)
                turns = db.query(AgentTurn).filter_by(run_id=rid).all()
                assert all("structuredContent" not in t.pi_entries_json for t in turns)
            print(f"Tool discovery: {matched}/{len(expected)} Chinese, loaded={loaded}, abandoned={abandoned}, "
                  f"initial tools={len(before)} / {len(json.dumps(before, ensure_ascii=False, separators=(',', ':')))} chars.")
            assert report["hits"] == expected, report
            assert set(expected) <= set(report["available"]) and "workbook_prepare" not in report["available"]
            assert report["sources"] == 2 and set(report["tables"]) == {table, "orders", "sites"}
            assert len(report["errors"]) == 2 and "TOOL_RESOURCE_UNAVAILABLE" in report["errors"]
            assert loaded == {"result_profile"} and abandoned <= 1
        if server.survey:
            external = root / "external.sqlite"
            with closing(sqlite3.connect(external)) as connection, connection:
                connection.execute("CREATE TABLE registry(invoiceId INTEGER PRIMARY KEY, label TEXT)")
                connection.execute("INSERT INTO registry VALUES (1,'a'), (2,'b'), (-1,'c')")
            profile_data = post(prefix + f"profiles.create?project_id={project}", name="Registry",
                                provider="sqlite", environment="test", is_read_only=True,
                                initial_database_name=str(external), initial_database_display_name="Registry")
            server.external_id = profile_data["databases"][0]["id"]
            post(prefix + f"catalog.refresh?project_id={project}", database_id=server.external_id)
            rid = post(path + "/inputs", content="/skill:data-exploration 再比较新登记簿，哪些字段可能相关？",
                       idempotency_key="compare-sources")["run_id"]
            run = settled(client, "/api/v1/" + path, rid)
            assert run["status"] == "completed", run["status"]
            prompt = json.dumps(server.requests[2], ensure_ascii=False)
            assert "skill name=" in prompt and "缩小范围" in prompt
            assert "historical_query_patterns" in prompt
            cross = json.loads(server.cross)
            assert cross["status"] == "succeeded", cross
            candidates = cross["facts"]["cross_source_paths"]
            assert candidates and not any(p["verified"] for p in candidates)
            assert any(["invoice_id", "invoiceId"] in p["steps"][0]["columns"] for p in candidates)
            print("PASS: native skill, completed query context and cross-source comparison.")
            server.windows = [
                (server.database_id, f'SELECT invoice_id FROM "{invoices}" ORDER BY invoice_id LIMIT 10'),
                (server.external_id, "SELECT invoiceId FROM registry"),
            ]
            rid = post(path + "/inputs", content="捕获两个键窗口核对这个关联。", idempotency_key="measure-windows")["run_id"]
            run = settled(client, "/api/v1/" + path, rid)
            if run["status"] != "completed":
                with SessionLocal() as db:
                    print([(c.tool_name, c.status) for c in db.query(AgentToolInvocation).filter_by(run_id=rid)])
                raise AssertionError((str(run)[:900], getattr(server, "measured", "")[:500]))
            assert "Script completed" in server.measured, server.measured[:500]
            counts = json.loads(server.measured[server.measured.index("{"):])["row"]
            assert [int(counts[k]) for k in ("inner_rows", "left_unmatched_rows", "right_unmatched_rows")] == [2, 8, 1]
            print("PASS: 2 joined rows, 8 and 1 unmatched in the two windows.")


if __name__ == "__main__":
    if "--worker" not in sys.argv:
        with TemporaryDirectory() as temp:
            sys.exit(subprocess.call([sys.executable, "-m", "verification.testkit.pi_data_codemode",
                                      *sys.argv[1:], "--worker", temp]))
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.visits = "--visits" in sys.argv
        server.survey = "--survey" in sys.argv
        server.uci = "--uci" in sys.argv or server.visits or server.survey
        server.fields = ("purchased", "product_pages") if server.visits else ("market", "units")
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            verify(Path(sys.argv[-1]), server)
        finally:
            server.shutdown()
