"""Versioned task bindings; legacy checklists are not delivery receipts."""
from copy import deepcopy
from .store import Conflict, decode

DEFAULT = "standard-delivery@1"
ROOK = "rook-delivery@1"

def template(ident, name, stages):
    return {"id": ident, "name": name, "stages": [
        {"id": key, "title": label, "acceptance": gate}
        for key, label, gate in stages
    ]}

TEMPLATES = {
    DEFAULT: template(DEFAULT, "通用交付", [
        ("implementation", "实施", "有明确交付候选或结果"),
        ("verification", "验收", "核对通过并保存证据"),
        ("delivery", "交付", "交付结果已确认"),
    ]),
    ROOK: template(ROOK, "Rook 研发交付", [
        ("development", "开发", "最新 main 的独立 worktree，最多 2 个开发 Agent，保留候选与测试"),
        ("review", "Review", "独立审核同一候选，结论和缺口可查询"),
        ("multica", "Multica 上传评估", "上传同一候选，完成 Multica 评估并保存记录"),
        ("merge", "合入", "有实际合入回执，不能用批准代替"),
        ("production", "主流量上线", "有明确授权和主流量上线回执，不能用合入或 Multica 代替"),
    ]),
}

def bind(ident=None, todo_id=None, default=None):
    ident = ident if ident is not None else (default or DEFAULT)
    if not isinstance(ident, str) or ident not in TEMPLATES:
        raise Conflict("unknown Pipeline template; use " + ", ".join(TEMPLATES))
    return {**deepcopy(TEMPLATES[ident]), "ownerTodoId": todo_id}


def key(binding, stage_id):
    return "delivery/" + binding["id"] + "/" + stage_id


def _artifact(s, todo, ref):
    if not isinstance(ref, str) or not ref.startswith("artifact:"):
        return False
    return bool(s.row("SELECT 1 FROM artifact_versions v JOIN artifacts a ON a.id=v.artifact_id "
                      "WHERE v.id=? AND a.todo_id=?", (ref[9:], todo)))


def project(s, binding):
    if not isinstance(binding, dict) or binding.get("id") not in TEMPLATES:
        return None
    # Pinned contract is authoritative; never classify a task by project name.
    owner = binding.get("ownerTodoId")
    stages, prev_done, current = [], True, None
    for index, d in enumerate(binding["stages"]):
        records = s.rows("SELECT todo_id,status,evidence,updated FROM phases WHERE phase_key=? "
                         "AND (? IS NULL OR todo_id=?)", (key(binding, d["id"]), owner, owner))
        records = [r for r in records if not s.transferred_out(r["todo_id"])]
        row = records[0] if len(records) == 1 else None
        evidence = decode(row["evidence"]) if row else []
        exact = [e for e in evidence if row and _artifact(s, row["todo_id"], e)]
        observed = row["status"] if row else "pending"
        conflict = len(records) > 1 or (row and (not prev_done and observed != "pending" or observed == "completed" and not exact))
        status = "unverified" if conflict else observed
        if d["id"] == "production" and status == "completed":
            merge = next((p for p in stages if p["id"] == "merge"), None)
            if merge and not (set(exact) - set(merge["evidence"])):
                status = "unverified"
        if current is None and status in ("active", "reviewing", "blocked", "unverified"):
            current = d["id"]
        stages.append({**d, "ordinal": index, "status": status, "evidence": exact,
                       "todoId": row["todo_id"] if row else owner, "updated": row["updated"] if row else None})
        prev_done = prev_done and status == "completed"
    return {"id": binding["id"], "name": binding["name"], "stages": stages, "currentId": current}


def record(s, binding, todo, stage_id, status, evidence, generation, revision):
    if not binding:
        raise Conflict("this legacy task has no bound Pipeline")
    definition = next(((i,d) for i,d in enumerate(binding["stages"]) if d["id"] == stage_id),None)
    if not definition:
        raise Conflict("stage not in bound Pipeline")
    owner = binding.get("ownerTodoId")
    if owner and owner != todo:
        raise Conflict("only the bound delivery Todo may record this Pipeline")
    if status == "completed" and not evidence:
        raise Conflict("completion requires at least one pinned artifact version")
    if any(not _artifact(s,todo,ref) for ref in evidence):
        raise Conflict("evidence must be artifact:<version-id> owned by this Todo")
    i, d = definition
    p = project(s,binding)
    if any(stage["status"] != "completed" for stage in p["stages"][:i]):
        raise Conflict("earlier Pipeline stage not completed")
    if stage_id == "production" and status == "completed":
        merge_evidence = {ref for stage in p["stages"] if stage["id"] == "merge" for ref in stage["evidence"]}
        if not (set(evidence) - merge_evidence):
            raise Conflict("production needs a distinct main-traffic receipt, not the merge receipt")
    if any(stage["todoId"] not in (None,todo) for stage in p["stages"]):
        raise Conflict("Pipeline already recorded by a different Todo")
    if any(stage["status"] != "pending" for stage in p["stages"][i+1:]) and status != "completed":
        raise Conflict("cannot reopen an earlier stage while later stages are recorded")
    return s.upsert_phase(todo,key(binding,stage_id),d["title"],i,status,d["acceptance"],evidence,
                          generation=generation,expected_revision=revision)
