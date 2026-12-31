"""Bind a foreground Pi turn to the same Data operations as the preparation Dock."""
from dataclasses import dataclass, field
import json
import re

from engine.agent.repositories.run import RunRepository
from engine.agent.resource_refs import resource_refs_for_run
from engine.attachments import require_session
from engine.dlc.action_runs import invoke_action_tool
from engine.dlc.api import DlcActionRunResult, DlcOperationContext, DlcOperationError
from engine.pi_host.flow_python import run_local
from engine.pi_host.interaction import confirm


@dataclass
class _TurnActions:
    session_id: str
    run_id: str
    dispatch: dict
    artifacts: list = field(default_factory=list)

    def start(self, *, title, question, requested_resources, session_id=None, idempotency_key=None):
        # No admission or nested lease. The dispatcher resolves each exact selector
        # against this run's resource boundary, including freshly published bundles.
        if session_id != self.session_id or idempotency_key:
            raise ValueError("Session mismatch")
        return _TurnActions(self.session_id, self.run_id, self.dispatch)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def invoke(self, name, args):
        result = invoke_action_tool(name, args, run_id=self.run_id, **self.dispatch)
        self.artifacts.extend(result.artifacts)
        return result

    def complete(self, *, summary, selected_artifact_id=None):
        if selected_artifact_id and not any(a.id == selected_artifact_id for a in self.artifacts):
            raise ValueError("Unknown artifact")
        return DlcActionRunResult(run_id=self.run_id, session_id=self.session_id, artifacts=tuple(self.artifacts))


def _history_summary(report, file_sha):
    nodes = report["results"]
    summary = {key: report[key] for key in ("id", "started", "actor", "revision")}
    summary["nodes"] = {n["id"]: n["status"] for n in nodes}
    if errors := {n["id"]: n["error"] for n in nodes if n.get("error") and n["status"] != "blocked"}:
        summary["errors"] = errors
    if file_sha and report.get("file_sha"):
        summary["matches_recorded_file"] = file_sha == report["file_sha"]
    for key in ("comparison", "target", "cancelled", "running"):
        if report.get(key):
            summary[key] = report[key]
    return summary


def data_flow(harness, host, lease, run_id, turn_id, tools, args):
    action = args["action"]
    flow = args["flow"]
    if not isinstance(flow, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,64}", flow):
        raise ValueError("Invalid flow")
    with harness.session_factory() as db:
        run = RunRepository(db).get(run_id)
        project = str(require_session(db, lease.session_id).project_id)
        root, = (r for r in resource_refs_for_run(db, run) if r.kind == "dbfox.workspace.root")
        refs = tuple(d.to_scope_ref() for d in harness.discover(db, run_id) if d.kind == "dbfox.core.attachment")
    resolve = next(r.resolver for r in harness.snapshot.resource_resolvers if r.kind == root.kind)
    folder = resolve(root)
    allowed = {harness.registry.key_of(harness.registry.require(t.name)).local_name: t.name
               for t in tools.tools if t.owner_id == "dbfox.data"}
    actions = _TurnActions(lease.session_id, run_id, dict(
        owner_tools={k: v for k, v in allowed.items() if k in {"sql_validate", "sql_execute_readonly", "dataset_materialize"}},
        dispatcher=harness.tool_dispatcher, lease=lease, turn_id=turn_id, materialization=tools,
        session_factory=harness.session_factory, control=host.control))

    def run_python(**job):
        message = (f"{flow}.flow.json · {job['node']} · 输入 {', '.join(job['inputs'])}\n"
                   "将在本机以当前用户权限运行，可访问文件和网络。只允许你信任的代码。\n"
                   + json.dumps(job["params"], ensure_ascii=False) + "\n\n" + job["code"])
        if not confirm(run_id, host, {"title": "运行 Python 数据节点", "message": message}):
            raise DlcOperationError(code="FLOW_REVIEW_REQUIRED", message="未获授权，请勿重试。")
        resolve(root)
        return run_local(**job)

    def call(name, payload):
        contribution = harness.snapshot.get_operation("dbfox.data", name)
        if contribution is None:
            raise ValueError("Operation unavailable")
        spec = contribution.spec
        context = DlcOperationContext(dlc_id="dbfox.data", operation_name=name, project_id=project,
            session_id=lease.session_id, invocation_id="pi_" + run_id, action_runs=actions,
            resource_refs=refs, run_python=run_python,
            is_cancelled=lambda: host.closed.is_set() or host.control.is_cancel_requested())
        result = spec.handler(spec.input_model.model_validate(payload), context)
        return result.model_dump(mode="json", exclude_none=True)

    if action == "sources":
        data = call("datasets.list", {"search": args.get("search", ""), "offset": args.get("offset", 0)})
        return {"sources": data["capture_sources"], "next_offset": data.get("next_offset"),
                "datasets": [{k: item[k] for k in ("database_id", "resource_version", "name", "row_count")}
                             for item in data["datasets"]]}
    if action in {"links", "run"}:
        file = folder.read_text_file(flow + ".flow.json")
        definition = json.loads(file.content.lstrip("\ufeff"))
        if not isinstance(definition, dict) or definition.get("flow") != flow:
            raise ValueError("Flow and filename must match")
        if action == "links":
            nodes = {node["id"]: node for node in definition["nodes"]}
            step = nodes[args["target"]]
            return call("flows.links", {"sources": [nodes[key] for key in step["inputs"]]})
        return call("flows.run", dict(definition=definition, file_sha=file.sha256,
                                      target=args.get("target"), resume=args.get("resume")))
    runs = call("flows.history", {"flow": flow})["runs"]
    if action == "history":
        file_sha = None
        if any(r.get("file_sha") for r in runs):
            try:
                file_sha = folder.read_text_file(flow + ".flow.json").sha256
            except (ValueError, OSError, KeyError):
                pass  # History remains available after a file is moved or removed.
        return {"runs": [_history_summary(r, file_sha) for r in runs]}
    if action != "preview":
        raise ValueError("Unknown operation")
    report = next((r for r in runs if not args.get("run_id") or r["id"] == args["run_id"]), None)
    result = next((r for r in (report or {}).get("results", []) if r["id"] == args["target"]), None)
    if not result:
        raise ValueError("Node unavailable")
    if "output" not in result:
        return {"node": result}
    page = call("flows.preview", {**result["output"], "offset": args.get("offset", 0),
                                  "sort_by": args.get("sort_by"), "descending": args.get("descending", False),
                                  "fields": args.get("fields", []), "subset": args.get("subset", "all")})
    return {"node": result, **page}
