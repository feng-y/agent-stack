"""Import Orca Task definitions into one Hoopoe Goal without importing foreign execution."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re

from . import group, handoff, pipeline
from .store import Conflict, Store, encode

MAX_TASKS = 100
MAX_SPEC = 16000
MAX_INPUT = 4 * 1024 * 1024
TASK_ID = re.compile(r"task_[A-Za-z0-9_-]{1,64}\Z")
RUN_ID = re.compile(r"run_[A-Za-z0-9_-]{1,64}\Z")
NAMESPACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
ACCEPTANCE = "Return the requested work and evidence in the Task spec. Do not infer acceptance from agent exit."


def definitions(data):
    """Accept native --full JSON Task/Task-list envelopes or a batch of those records."""
    if isinstance(data, dict):
        if data.get("ok") is not True or not isinstance(data.get("result"), dict):
            raise Conflict("expected successful Orca --full --json Task export")
        result = data["result"]
        data = result.get("tasks", [result.get("task")])
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_TASKS:
        raise Conflict("import 1 to 100 Tasks from one Orca Run")
    rows = {}
    run = None
    for item in data:
        if not isinstance(item, dict):
            raise Conflict("expected an Orca Task record")
        ident, parent, run_id = (item.get(k) for k in ("id", "parent_id", "run_id"))
        spec = item.get("spec")
        if not isinstance(ident, str) or not TASK_ID.fullmatch(ident) or ident in rows:
            raise Conflict("invalid or duplicate Orca Task ID")
        if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id) or run not in (None, run_id):
            raise Conflict("all imported Tasks must belong to the same Orca Run")
        if parent is not None and (not isinstance(parent, str) or not TASK_ID.fullmatch(parent)):
            raise Conflict("invalid Orca parent Task ID")
        if not isinstance(spec, str) or not spec.strip() or len(spec) > MAX_SPEC or "\x00" in spec:
            raise Conflict("invalid Orca Task spec")
        deps = item.get("deps", [])
        if isinstance(deps, str):
            try:
                deps = json.loads(deps)
            except ValueError as e:
                raise Conflict("invalid Orca Task dependencies") from e
        if not isinstance(deps, list) or any(not isinstance(d, str) or not TASK_ID.fullmatch(d) for d in deps):
            raise Conflict("invalid Orca Task dependencies")
        if len(deps) != len(set(deps)):
            raise Conflict("duplicate Orca Task dependencies")
        names = {k: item.get(k) for k in ("task_title", "display_name")}
        if any(v is not None and (not isinstance(v, str) or len(v) > 200 or "\x00" in v) for v in names.values()):
            raise Conflict("invalid Orca Task title or display name")
        rows[ident] = {"id": ident, "run_id": run_id, "parent_id": parent, "spec": spec, "deps": deps, **names}
        run = run_id
    ordered, done, visiting = [], set(), set()
    def visit(ident, relation, output):
        if ident in visiting:
            raise Conflict("cyclic Orca Task " + relation)
        if ident in done:
            return
        if ident not in rows:
            raise Conflict("include all related Orca Tasks in the same import: " + ident)
        visiting.add(ident)
        links = rows[ident]["deps"] if relation == "dependencies" else [rows[ident]["parent_id"]]
        for other in links:
            if other is not None:
                visit(other, relation, output)
        visiting.remove(ident)
        done.add(ident)
        output.append(rows[ident])
    for ident in sorted(rows):
        visit(ident, "parents", [])
    done.clear()
    for ident in sorted(rows):
        visit(ident, "dependencies", ordered)
    return run, ordered


def import_definitions(catalog, source, project, data, *, scope, pipeline_id=pipeline.DEFAULT):
    if not isinstance(source, str) or not NAMESPACE.fullmatch(source):
        raise Conflict("choose a stable source namespace for this Orca installation")
    if not isinstance(project, str) or not project.strip() or len(project) > 80 or "\x00" in project:
        raise Conflict("locally selected project is required")
    if scope not in ("observe", "develop"):
        raise Conflict("select a local execution scope")
    run, rows = definitions(data)
    # Stable ingress identity belongs to the source Run, not any foreign dispatch or terminal.
    key = "orca:" + source + ":" + run
    name = "orca-" + hashlib.sha256(key.encode()).hexdigest()[:24]
    digest = hashlib.sha256(encode({"tasks": rows, "project": project, "scope": scope,
                                    "pipeline": pipeline_id}).encode()).hexdigest()
    catalog = Path(catalog)
    authority = ["worktree", "launch", "send"] if scope == "develop" else []
    with handoff.catalog_lock(catalog):
        root = catalog / name
        existed = root.exists()
        if existed:
            if handoff.meta(root).get("orcaImportFingerprint") != digest:
                raise Conflict("Orca Run already imported with different definitions or local scope")
        else:
            root = handoff.create(
                catalog, name, project, "Orca " + run, source=key, pipeline_id=pipeline_id,
                initial_todos=[{"id": r["id"], "goal": r["spec"], "acceptance": ACCEPTANCE,
                                "authority": authority, "depends_on": r["deps"]} for r in rows],
                metadata={"orcaImportFingerprint": digest, "orcaRunId": run,
                          "orcaTasks": [{k: v for k, v in r.items() if k != "spec"} for r in rows]},
            )
        with closing(Store(root)) as s:
            group.human_only(s)
            tasks = []
            for r in rows:
                t = s.todo(r["id"])
                tasks.append({**r, "status": t["status"], "unmetDependencies": t["unmet_dependencies"],
                              "schedulable": s.ready(t)})
            return {"thread": name, "runId": run, "created": not existed, "started": False, "tasks": tasks}
