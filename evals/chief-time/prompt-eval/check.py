"""Check historical provenance and the evaluated local Goal role."""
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
# Exact reviewed documentation deltas. Historical native evidence is still
# checked against its original bytes. The second revision documents the
# existing authority/review gates for the GitHub transport and the authorized
# start-intent recovery path; the third documents transfer-todo. Neither
# claims a new native behavioral eval.
LOCAL_GOAL_OPERATIONS_REVIEWED=(
    "3a51c551b5d7a6d1501dbed5dabfb3e603eb958c5067b027f7f4035324ec09cb",
    "3dd6b14b1bb0a14d95fa84385d36f9a9a28ea3718a188d3293bacefc4a1dd2a4",
    "62cd6f0bd627cfcab21c3730b1e5698e7888d6b5f22990f99c2a7393b6487646",
    # Layout-only: point the unchanged verification command at hoopoe/tests.
    "6b8a919eaab389a5a4472bc7890776003f2dedfc9bb48e523065352cb9525158",
)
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
    assert set(local["sources"])==set(LOCAL_GOAL_SOURCES),"local Goal eval record omits an evaluated input"
    for path,digest in local["sources"].items():
        assert hashlib.sha256(blob(path)).hexdigest()==digest,\
            "local Goal eval record does not describe the inputs it ran on: "+path
    # The historical evidence covers only the bytes it read. Only operations.md
    # may differ, and only as the single reviewed document delta.
    for path,digest in local["sources"].items():
        current_path=REPO/path.replace("skills/chief-time/", "hoopoe/", 1)
        current=sha(current_path)
        if path=="skills/chief-time/references/operations.md":
            assert current in (digest,*LOCAL_GOAL_OPERATIONS_REVIEWED),\
                "unreviewed operations.md revision: "+current
        elif path=="evals/chief-time/prompt-eval/local_goal_real.py":
            expected=blob(path).replace(b'"skills/chief-time"', b'"hoopoe"')
            assert current_path.read_bytes()==expected,"runner changed beyond the move"
        else:
            assert current==digest,"unevaluated change to a local Goal input: "+path
    # The current runner and operating contract must still cover the commands it
    # exercised; this is additive to the byte pin, not a replacement for it.
    historical=scoped_commands(blob("evals/chief-time/prompt-eval/local_goal_real.py"))
    current=scoped_commands((REPO/"evals/chief-time/prompt-eval/local_goal_real.py").read_bytes())
    assert historical==current,"local Goal scoped commands changed after their evaluation: "+\
        ", ".join(sorted(set(current)^set(historical)))
    contract=(REPO/"hoopoe/references/operations.md").read_text()
    missing=[c for c in historical if not re.search(r"(?<![\w-])"+re.escape(c)+r"(?![\w-])",contract)]
    assert not missing,"current operating contract no longer documents the evaluated commands: "+", ".join(missing)
    assert local["scoped_native_tools"]
    assert local["dispatches"]==2 and local["human_followup_messages"]==0
    assert local["verification"]=={"failed_before_correction":True,"passed_after_correction":True}
    assert local["cross_goal_adoption"]=="rejected"
    assert local["worker_native_session_preserved"] and local["chief_native_session_preserved"]
    assert local["worker_retirement"]["state"]=="finished" and local["worker_retirement"]["exit_code"]==0
    print("Chief eval gate passed: historical Todos and Rook bindings, native local Goal evidence")
if __name__=="__main__":main()
