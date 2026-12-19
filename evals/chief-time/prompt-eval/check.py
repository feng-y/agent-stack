"""Check historical replay provenance and the current local Goal contract separately."""
import hashlib
import json
import re
import statistics
import subprocess
from pathlib import Path

import score
import rook_score

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[2]
# The native local Goal round ran against these exact inputs; the record's
# source hashes are checked against those committed bytes, never today's tree.
LOCAL_GOAL_BASE="a05896814ba324469216148815badc07f08dec1d"
LOCAL_GOAL_SOURCES=("skills/chief-time/SKILL.md","skills/chief-time/references/operations.md",
                    "evals/chief-time/prompt-eval/local_goal_real.py")
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def blob(path):
    try:
        return subprocess.run(["git","show",LOCAL_GOAL_BASE+":"+path],cwd=REPO,check=True,
                              capture_output=True).stdout
    except (OSError,subprocess.CalledProcessError) as e:
        raise SystemExit("local Goal evidence needs git history at "+LOCAL_GOAL_BASE+": "+str(e))
def scoped_commands(source):
    match=re.search(r"const commands = \[([^\]]*)\]",source.decode())
    assert match,"local Goal runner no longer declares its scoped commands"
    return re.findall(r"'([^']+)'",match.group(1))

def check_set(m,record_name,runs,results_name,grader):
    record=json.loads((HERE/record_name).read_text())
    assert record["manifest_sha256"]==sha(HERE/"source.json"),"eval evidence refers to a different prompt revision: "+record_name
    results={}
    for arm in ("baseline","candidate"):
        reps=[]
        for r in record["runs"]:
            if r["arm"]!=arm:continue
            f=HERE/runs/r["name"]/"result.json"
            assert sha(f)==r["result_sha256"]
            assert r["baseline_sha256"]==m["baseline_sha256"]
            if arm=="candidate":
                assert r["binding_sha256"]==m["native_binding_sha256"]
                assert r["operations_sha256"]==m["operations_sha256"]
                assert {"role.md","todos-chief-prompt-v2.md","operations.md","cases.json"}<=set(r["loaded_references"])
            else:assert {"role.md","cases.json"}<=set(r["loaded_references"])
            reps.append(grader.grade(json.loads(f.read_text()),arm))
        assert len(reps)==3
        results[arm]={"replicates":reps,"median":statistics.median(r["score"] for r in reps)}
    c=results["candidate"]
    results["pass"]=c["median"]>=results["baseline"]["median"] and all(sum(r["cases"][x["id"]] for r in c["replicates"])>=2 for x in grader.CASES) and not any(r["critical"] for r in c["replicates"])
    assert results==json.loads((HERE/results_name).read_text()),"stored score differs from frozen rubric: "+results_name
    assert results["pass"],"prompt binding evaluation did not pass: "+record_name

def check_local_goal_provenance(local):
    assert set(local["sources"]) == set(LOCAL_GOAL_SOURCES), "local Goal eval record omits an evaluated input"
    for path,digest in local["sources"].items():
        assert hashlib.sha256(blob(path)).hexdigest() == digest, (
            "local Goal eval record does not describe the inputs it ran on: "+path)


def check_current_contract(skill, historical_runner, current_runner):
    # Current content can evolve. Old native evidence still describes only the
    # historical inputs; this check guards the public commands, not their wording.
    assert (skill/"SKILL.md").read_text().strip(), "current local Goal Skill is empty"
    historical = set(scoped_commands(historical_runner))
    current = set(scoped_commands(current_runner))
    missing = historical - current
    assert not missing, "local Goal runner dropped covered commands: "+", ".join(sorted(missing))
    contract = (skill/"references/operations.md").read_text()
    undocumented = [c for c in sorted(current)
                    if not re.search(r"(?<![\w-])"+re.escape(c)+r"(?![\w-])",contract)]
    assert not undocumented, "current operating contract omits scoped commands: "+", ".join(undocumented)


def main():
    m=json.loads((HERE/"source.json").read_text())
    skill=REPO/"hoopoe"
    paths={"baseline_sha256":skill/"references/todos-chief-prompt-v2.md",
           "cases_sha256":HERE/"cases.json","rubric_sha256":HERE/"score.py",
           "rook_cases_sha256":HERE/"rook-cases.json","rook_rubric_sha256":HERE/"rook_score.py"}
    for name,p in paths.items():
        assert sha(p)==m[name],"unevaluated change: "+str(p)
    original=paths["baseline_sha256"].read_bytes()
    assert len(original)==m["baseline_bytes"] and len(original.decode())==m["baseline_chars"]
    check_set(m,"run-record.json",Path("runs"),"results.json",score)
    check_set(m,"rook-run-record.json",Path("rook-runs"),"rook-results.json",rook_score)
    local=json.loads((HERE/"local-goal-result.json").read_text())
    check_local_goal_provenance(local)
    check_current_contract(skill, blob("evals/chief-time/prompt-eval/local_goal_real.py"),
                           (HERE/"local_goal_real.py").read_bytes())
    assert local["scoped_native_tools"]
    assert local["dispatches"]==2 and local["human_followup_messages"]==0
    assert local["verification"]=={"failed_before_correction":True,"passed_after_correction":True}
    assert local["cross_goal_adoption"]=="rejected"
    assert local["worker_native_session_preserved"] and local["chief_native_session_preserved"]
    assert local["worker_retirement"]["state"]=="finished" and local["worker_retirement"]["exit_code"]==0
    print("Chief eval gate passed: historical evidence and current command contract; no live prompt run claimed")
if __name__=="__main__":main()
