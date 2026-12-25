"""Gate local scripted demonstrations using Pi feedback and independent oracles."""

from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from hashlib import sha256

from training.pi_study import tasks, teacher
from training.scenarios import digest


def require(ok, key):
    if not ok:
        raise ValueError(key)


def verify(task, row):
    key = task.key
    require(task.split == row["split"] == "train" and row["origin"] == "synthetic", key)
    require(
        row["task_digest"] == digest(asdict(task))
        and row["answer"] == task.answer
        and row["status"] == "completed"
        and not row["cut"],
        key,
    )
    with TemporaryDirectory() as folder:
        db = Path(folder) / "verify.sqlite"
        task.materialize(db)
        require(sha256(db.read_bytes()).hexdigest() == row["dataset"], key)
    steps = row["trace"]
    require(
        steps[0]["messages"][-1] == dict(role="user", content=[dict(type="text", text=task.question)]),
        key,
    )
    calls = []
    database = json.loads(steps[0]["target"]["tool_calls"][0]["function"]["arguments"])["database_id"]
    previous = []
    good = []
    for n, step in enumerate(steps):
        require(step["messages"] == steps[0]["messages"] + previous, key)
        target = teacher(task, database, step)
        if n == len(steps) - 1:
            require(step["target"] == target == {"role": "assistant", "content": task.answer}, key)
        else:
            invocation = target["tool_calls"][0]
            invocation["id"] = f"call_{n}_0"
            require(step["target"] == target, key)
            msg, reply = steps[n + 1]["messages"][-2:]
            actual = msg["tool_calls"][0]
            require(
                msg["role"] == "assistant"
                and reply["role"] == "tool"
                and len(msg["tool_calls"]) == 1
                and actual["id"] == reply["tool_call_id"] == invocation["id"]
                and actual["function"]["name"] == invocation["function"]["name"]
                and json.loads(actual["function"]["arguments"])
                == json.loads(invocation["function"]["arguments"]),
                key,
            )
            previous.extend([msg, reply])
            f = invocation["function"]
            if "__" not in f["name"]:
                expected = {
                    "read": "ok,ms\n1,8\n0,999\n1,10\n1,6\n1,70\n1,9",
                    "powershell": "5 9 70",
                    "bash": "5 9 70",
                }
                text = reply["content"].strip().replace("\r\n", "\n")
                require(
                    (
                        ("__catalog_note:" in text)
                        if f["name"] == "tool_search"
                        else text == expected[f["name"]]
                    ),
                    key,
                )
                good.append(dict(**step, source=row["task_digest"], turn=n))
                continue
            feedback = json.loads(reply["content"])
            calls.append([f["name"], feedback["status"]])
            if task.scenario == "latency" and n == len(steps) - 2:
                require(feedback["facts"]["agent_notes"]["items"][0]["topic"] == "长尾耗时", key)
            sql = json.loads(f["arguments"]).get("sql")
            if sql and sql == task.invalid_sql:
                require(
                    feedback["status"] == "failed" and "schema_error" in feedback["error_message"], key
                )
                continue
            require(feedback["status"] == "succeeded", key)
            if f["name"].endswith("__schema_inspect"):
                facts = feedback["facts"]
                require(facts["database_id"] == database, key)
                inspected = {
                    inspection["details"]["name"]: [c["name"] for c in inspection["details"]["columns"]]
                    for inspection in facts["inspections"]
                }
                require(inspected == {t.name: t.columns for t in task.tables[:-1]}, key)
            if f["name"].endswith("__schema_list"):
                require({t["table_name"] for t in feedback["facts"]["tables"]} == set(task.schema), key)
            if sql:
                expected = task.oracle if sql == task.sql else list(task.check_rows)
                require(feedback["facts"]["rows"] == expected and not feedback["facts"]["truncated"], key)
        good.append(dict(**step, source=row["task_digest"], turn=n))
    require(calls == row["calls"], key)
    return good


def main(folder, out, extra=None):
    rows = []
    manifest = []
    groups = [tasks(phase) for phase in ("teach", "dev", "test", "transfer")]
    if extra:
        groups[0].extend(tasks("enrich"))
    for attr in ("schema_family", "intent_family", "scenario"):
        sets = [{getattr(t, attr) for t in group} for group in groups]
        require(len(set.union(*sets)) == sum(map(len, sets)), attr)
    for task in groups[0]:
        path = (
            extra if task.scenario == "latency" else folder
        ) / f"{task.scenario}-{task.key[-6:]}-E1K0.json"
        row = json.loads(path.read_text(encoding="utf8"))
        accepted = verify(task, row)
        rows.extend(accepted)
        manifest.append(
            dict(
                scenario=task.scenario,
                schema=task.schema_family,
                intent=task.intent_family,
                source=row["origin"],
                task_digest=row["task_digest"],
                database_sha256=row["dataset"],
                trace_sha256=sha256(path.read_bytes()).hexdigest(),
                calls=row["calls"],
                expected=task.oracle,
                supervised=[s["turn"] for s in accepted],
            )
        )
    with out.open("x", encoding="utf8") as f:
        for step in rows:
            print(json.dumps(step, ensure_ascii=False), file=f)
    checksum = sha256(out.read_bytes()).hexdigest()
    with out.with_suffix(".manifest.json").open("x", encoding="utf8") as f:
        json.dump(dict(data_sha256=checksum, cases=manifest), f, ensure_ascii=False, indent=2)
    print(len(rows), checksum)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
