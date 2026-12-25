"""One isolated desktop Pi experiment. Offline registration unless --live is explicit."""

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from getpass import getpass
from hashlib import sha256
import json
import os
import re
from pathlib import Path
from secrets import token_hex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from fastapi.testclient import TestClient
from training.field_cases import CASES, VERSION, PREVIOUS, PRICE_SOURCE, materialize
from training.field_check import (
    require,
    sources,
    fingerprint,
    oracle,
    artifact_check,
    validate_splits,
    write_reference,
)

MODEL = "deepseek-flash"
CARD_URL = "https://card.nassaapi.xyz/v1"
CARD_MODEL = "deepseek-v4-pro"


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")


def setup(root):
    for k in tuple(os.environ):
        if k.startswith("DBFOX_"):
            del os.environ[k]
    os.environ.update(
        TMP=str(root),
        TEMP=str(root),
        DBFOX_RUNTIME_DIR=str(root),
        DBFOX_ENGINE_TOKEN=token_hex(32),
        DBFOX_DATABASE_URL="sqlite:///" + (root / "metadata.sqlite").as_posix(),
        DBFOX_PRODUCT_RUNTIME="1",
    )
    profile = root / "pi"
    (profile / "extensions").mkdir(parents=True)
    shutil.copyfile(Path(__file__).with_name("observe.mjs"), profile / "extensions/observe.ts")
    save(profile / "trust.json", {"extensions": True})
    cwd = root / "probe"
    cwd.mkdir()
    from engine.pi_host.transport import private_env, node_path

    node = node_path()
    probe = subprocess.run(
        [node, "training/field_probe.mjs", str(profile), str(cwd)],
        env=private_env(node, str(cwd)),
        check=True,
        stdout=subprocess.PIPE,
        encoding="utf8",
    )
    trace = profile / "events.jsonl"
    require(json.loads(trace.read_text(encoding="utf8"))["event"] == "session", "Observer not writable")
    trace.unlink()
    return json.loads(probe.stdout), trace


def post(client, path, **data):
    reply = client.post("/api/v1/" + path, json=data)
    reply.raise_for_status()
    return reply.json()


def register(client, work, dbs):
    project = post(client, "projects", name="Field study", idempotency_key=token_hex(16))["id"]
    binding = post(
        client,
        "dlcs/dbfox.workspace/operations/binding.create?project_id=" + project,
        root_path=str(work),
    )
    refs = [dict(kind="dbfox.workspace.root", id=binding["id"])]
    for path in dbs:
        ops = "dlcs/dbfox.data/operations/"
        info = post(
            client,
            ops + "profiles.create?project_id=" + project,
            name=path.stem,
            provider="sqlite",
            environment="test",
            is_read_only=True,
            initial_database_name=str(path),
            initial_database_display_name=path.stem,
        )
        database = info["databases"][0]["id"]
        post(client, ops + "catalog.refresh?project_id=" + project, database_id=database)
        refs.append(dict(kind="dbfox.data.database", id=database))
    return project, refs


@contextmanager
def login(client, card_ref=None):
    if card_ref:
        from engine.security.credential_vault import CredentialKind, get_credential_vault

        require(
            get_credential_vault().get(card_ref, expected_kind=CredentialKind.LLM_API_KEY),
            "Missing research card credential",
        )
        yield dict(
            provider="openai-chat", api_base=CARD_URL, model_name=CARD_MODEL, llm_credential_id=card_ref
        )
        return
    require(sys.stdin.isatty(), "Use an interactive terminal")
    secret = getpass("DeepSeek API key (hidden, temporary Pi login): ").strip()
    require(secret and not secret.startswith("!"), "Invalid API key")
    state = post(client, "pi/login", provider="deepseek", api_key=secret)
    del secret
    url = "/api/v1/pi/login/" + state["login_id"]
    try:
        while state["status"] == "pending":
            sleep(0.2)
            state = client.get(url).raise_for_status().json()
        require(state["status"] == "done" and state["credential_id"], "Pi login failed")
        yield dict(pi_provider="deepseek", model_name=MODEL, llm_credential_id=state["credential_id"])
    finally:
        if state.get("credential_id"):
            client.delete("/api/v1/pi/credentials/" + state["credential_id"]).raise_for_status()
        client.delete(url).raise_for_status()


def session(client, project, refs, case, credential, trace, folder, sid=None):
    from engine.pi_host import interaction
    from engine.db import SessionLocal
    from engine.models import AgentRun, AgentMessage

    c = CASES[case]
    prompt = c.question
    if case == "edit":
        original = json.loads(
            Path("training/runs/wave2/price/raw/outcome.json").read_text(encoding="utf8")
        )["answer"]
        require(
            sha256(original.encode()).hexdigest() == PRICE_SOURCE, "Original price application changed"
        )
        prompt += "\n" + original
    folder.mkdir()
    if not sid:
        sid = post(client, "conversations", project_id=project, resource_intents=refs)["session"]["id"]
    path = "conversations/" + sid
    start = monotonic()
    rid = post(
        client,
        path + "/inputs",
        content=prompt,
        **credential,
        idempotency_key=token_hex(16),
    )["run_id"]
    decisions = []
    try:
        while True:
            request = interaction.current(rid)
            if request and request.id not in {d["id"] for d in decisions}:
                print(json.dumps([request.title, request.message], ensure_ascii=False), flush=True)
                yes = input("Approve this operation under your OS account? [y/N] ") == "y"
                require(interaction.respond(rid, request.id, yes), "Confirmation expired")
                decisions.append({"id": request.id, "accepted": yes})
            runs = client.get("/api/v1/" + path).raise_for_status().json()["runs"]
            state = next(row["status"] for row in runs if row["id"] == rid)
            if state in {"completed", "failed", "cancelled"} or state.startswith("waiting"):
                break
            sleep(0.3)
    except (KeyboardInterrupt, EOFError):
        client.post("/api/v1/" + path + "/runs/" + rid + "/cancel").raise_for_status()
        raise
    finally:
        if trace.exists():
            shutil.copyfile(trace, folder / "events.jsonl")
            trace.unlink()
    with SessionLocal() as db:
        row = db.get(AgentRun, rid)
        msg = db.get(AgentMessage, row.assistant_message_id) if row.assistant_message_id else None
        answer = msg.content if msg else ""
    save(
        folder / "outcome.json",
        dict(
            status=state,
            case=case,
            session=sid,
            run=rid,
            seconds=round(monotonic() - start, 3),
            approvals=decisions,
            answer=answer,
        ),
    )
    return state


def inspect_calendar(client, project, root):
    """Validate the submitted binding before the isolated project closes."""
    answer = json.loads((root / "raw/outcome.json").read_text(encoding="utf8"))["answer"]
    headers = re.findall(r"^```dbfox-(?:app|ui)\r?\n([^\n]+)", answer, re.M)
    result = []
    save(root / "application.json", result)
    resources = client.get(f"/api/v1/projects/{project}/resources").raise_for_status().json()
    versions = {r["id"]: r["version"] for r in resources if r["kind"] == "dbfox.data.database"}
    for header in headers:
        try:
            meta = json.loads(header)
            for spec in [meta, *meta.get("sources", {}).values()]:
                if "query" not in spec:
                    continue
                query = spec["query"]
                db = query["database"]
                (param,) = query["params"]
                initial = meta["state"][param]
                payload = dict(
                    database_id=db,
                    resource_version=versions[db],
                    sql=query["sql"],
                    fields=spec["fields"],
                    parameters={param: initial},
                )
                path = "dlcs/dbfox.data/operations/query.application?project_id=" + project
                response = client.post("/api/v1/" + path, json=payload)
                if not response.is_success:
                    result.append(dict(rejected=response.status_code))
                    continue
                review = response.json()
                print(
                    json.dumps(
                        dict(
                            sql=query["sql"],
                            review_sql=review["review_sql"],
                            parameters=payload["parameters"],
                        ),
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
                if input("Approve this query for the initial month and October? [y/N] ") != "y":
                    result.append(dict(approved=False))
                    continue
                payload["approval"] = review["fingerprint"]
                for month in [initial, type(initial)(10)]:
                    payload["parameters"] = {param: month}
                    response = client.post("/api/v1/" + path, json=payload)
                    result.append(
                        dict(
                            month=month,
                            status=response.status_code,
                            rows=response.json().get("rows") if response.is_success else None,
                        )
                    )
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            result.append(dict(unsupported=type(exc).__name__))
        save(root / "application.json", result)


def background_usage(db, rid):
    # Background Pi intentionally excludes profile extensions. Count only
    # persisted public receipts. No inference about network retries.
    from sqlalchemy import text

    rows = db.execute(
        text(
            """SELECT sequence,status,usage_json,tool_calls_json
        FROM agent_turns WHERE run_id=:run ORDER BY sequence"""
        ),
        {"run": rid},
    )
    return [
        dict(
            sequence=n, status=s, usage=json.loads(usage), tools=[c["name"] for c in json.loads(calls)]
        )
        for n, s, usage, calls in rows
    ]


def observe_once(client, root, trace):
    """Only approve a reviewed one-shot plan through the product API."""
    from engine.db import SessionLocal
    from engine.models import AgentRun, AgentMessage

    def current():
        tasks = client.get("/api/v1/pi/tasks").raise_for_status().json()
        return tasks[0] if len(tasks) == 1 else None

    task = current()
    if (
        not task
        or task["status"] != "proposed"
        or task["plan"]["repeat"] != "once"
        or task["plan"].get("delay_minutes") != 1
    ):
        return
    print(json.dumps(task["plan"], ensure_ascii=False), flush=True)
    if input("Start this read-only one-shot task? [y/N] ") != "y":
        return
    folder = root / "trigger"
    folder.mkdir()
    start = monotonic()
    changes = [task]
    post(client, "pi/tasks/" + task["id"], revision=task["revision"], action="start")
    try:
        while True:
            item = current()
            require(item and item["id"] == task["id"], "Task changed")
            if item["status"] != changes[-1]["status"]:
                changes.append(item)
                save(folder / "states.json", changes)
            if item["status"] in {"blocked", "completed", "paused"}:
                break
            sleep(0.5)
    finally:
        if trace.exists():
            shutil.copyfile(trace, folder / "events.jsonl")
    rid = item["last"] or item["run"]
    with SessionLocal() as db:
        row = db.get(AgentRun, rid) if rid else None
        save(folder / "usage.json", background_usage(db, rid))
        msg = (
            db.get(AgentMessage, row.assistant_message_id) if row and row.assistant_message_id else None
        )
        save(
            folder / "outcome.json",
            dict(
                case="alarm",
                status=item["status"],
                session=item["session"],
                run=rid,
                seconds=round(monotonic() - start, 3),
                answer=msg.content if msg else "",
            ),
        )


def run(args):
    validate_splits()
    c = CASES[args.case]
    require(c.environment != "tenant", "No authorized tenant")
    require(not args.history or args.case in PREVIOUS, "No prior task")
    require(args.history or args.case != "revise", "Revision needs prior work")
    require(not args.live or args.allow_transfer, "External transmission must be explicitly authorized")
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    work = root / "project"
    dbs = materialize(c.environment, work)
    inputs = sources(work)
    expected = oracle(c.environment, work)
    reference = sha256(
        json.dumps(expected, ensure_ascii=False, sort_keys=True).encode("utf8")
    ).hexdigest()
    with TemporaryDirectory(dir=root, ignore_cleanup_errors=True) as private:
        probe, trace = setup(Path(private).resolve())
        if args.card_ref:
            save(trace.parent / "settings.json", {"retry": {"enabled": False}})
            probe = {k: probe[k] for k in ("events", "skills")}
            probe.update(id=CARD_MODEL, baseUrl=CARD_URL, api="openai-completions", route="card")
        from engine import main
        from engine.pi_host.compute_env import configure

        info = dict(
            version=VERSION,
            case=args.case,
            task=asdict(c),
            inputs=inputs,
            reference=reference,
            profile=probe,
            environment="files" if args.files_only else "catalog",
            history=args.history,
            compute=configure({"PATH": os.environ.get("PATH", "")}),
            live=args.live,
        )
        with TestClient(main.app, headers={"X-Local-Token": main.LOCAL_SECURE_TOKEN}) as client:
            project, refs = register(client, work, [] if args.files_only else dbs)
            info["bindings"] = [r["kind"] for r in refs]
            save(root / "setup.json", info)
            if not args.live:
                write_reference(root / "reference.json", expected)
                print("Registered offline", args.case, info["bindings"])
                return
            with login(client, args.card_ref) as ref:
                if args.history:
                    state = session(
                        client, project, refs, PREVIOUS[args.case], ref, trace, root / "history"
                    )
                    if state != "completed":
                        write_reference(root / "reference.json", expected)
                        print("Prior work incomplete", state)
                        return
                sid = None
                if args.case == "revise":
                    sid = json.loads((root / "history/outcome.json").read_text(encoding="utf8"))[
                        "session"
                    ]
                state = session(client, project, refs, args.case, ref, trace, root / "raw", sid)
                if state == "completed" and args.case == "alarm":
                    observe_once(client, root, trace)
                if state == "completed" and args.case == "calendar":
                    inspect_calendar(client, project, root)
            write_reference(root / "reference.json", expected)
            checks = {
                "status": state,
                "unchanged": all(
                    (work / k).is_file() and fingerprint(work / k) == v for k, v in inputs.items()
                ),
            }
            if args.case in {"mart", "supply", "claims", "propensity"}:
                try:
                    checks["artifact"] = artifact_check(args.case, work, expected)
                except (OSError, ValueError) as exc:
                    checks["artifact_failure"] = type(exc).__name__
            save(root / "checks.json", checks)
            print(checks)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("case", choices=CASES)
    p.add_argument("out", type=Path)
    p.add_argument("--history", action="store_true")
    p.add_argument("--files-only", action="store_true")
    p.add_argument("--live", action="store_true")
    p.add_argument("--allow-transfer", action="store_true")
    p.add_argument(
        "--card-ref", help="OS vault reference for the fixed research card endpoint, never a key"
    )
    run(p.parse_args())
