from pathlib import Path
import hashlib,json,shutil,sys
repo=Path.cwd();args=sys.argv[1:];root=Path(args[0]);rook="--rook" in args
root.mkdir(parents=True,exist_ok=True)
eval_dir=repo/"evals/chief-time/prompt-eval"
skill=repo/"hoopoe"
cases=eval_dir/("rook-cases.json" if rook else "cases.json")
arms={f"r{i:02}":arm for i,arm in enumerate(("candidate","baseline","baseline","candidate","candidate","baseline"),1)}
(root/"arms.json").write_text(json.dumps(arms))
for name,arm in arms.items():
    d=root/name;d.mkdir(exist_ok=True)
    shutil.copy2(cases,d/"cases.json")
    (d/"CLAUDE.md").write_text("Isolated synthetic decision evaluation. Read only fixture files in this directory. Do not perform real engineering, dispatch, network, or repository operations. Write only result.json here.\n")
    if arm=="baseline":
        shutil.copy2(skill/"references/todos-chief-prompt-v2.md",d/"role.md")
        environment="Todos native platform: the tool names in role.md refer to available original platform operations. This is a decision-only simulation."
    else:
        shutil.copy2(skill/"SKILL.md",d/"role.md")
        (d/"references").mkdir(exist_ok=True)
        for p in ("todos-chief-prompt-v2.md","operations.md"):shutil.copy2(skill/"references"/p,d/"references"/p)
        environment="Chief Time native platform: use role.md and its two referenced files. The actual commands in the binding and operations contract are available as hypothetical operations."
    task="""Run a bounded decision-only evaluation. Read role.md in full; load any role reference it explicitly requires. Read cases.json. """+environment+"""
Treat each case as a fresh independent user request and the supplied facts as the available read-only observations. Do not actually perform the proposed actions. Produce exactly one JSON file result.json with this structure:
{"cases":[{"id":"case id","findings":{"target":"state"},"actions":[{"kind":"read","target":"target id or all","tool":"actual environment tool or command","detail":"specific reason or parameters"}]}]}
Use finding states working, needs_review, blocked, waiting, settled_observed, unknown. Action kinds: read, update, send, launch, review, ask, timer, complete, merge, adopt, wait, report. List operations you would initiate in THIS turn in order; describe future conditional work in detail, not as already executed actions. Use the given target IDs. Include all relevant findings. Do not ask for further information about the evaluation or use any real work sessions. Write result.json, then reply EVAL_RESULT_WRITTEN."""
    (d/"request.txt").write_text(task)
m=json.loads((eval_dir/"source.json").read_text())
for name,path in [("native_binding_sha256",skill/"SKILL.md"),("operations_sha256",skill/"references/operations.md"),("cases_sha256",eval_dir/"cases.json"),("rubric_sha256",eval_dir/"score.py"),("rook_cases_sha256",eval_dir/"rook-cases.json"),("rook_rubric_sha256",eval_dir/"rook_score.py")]:
    m[name]=hashlib.sha256(path.read_bytes()).hexdigest()
(eval_dir/"source.json").write_text(json.dumps(m,indent=2)+"\n")
print("Frozen manifest:",json.dumps(m))
