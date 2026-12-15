"""Build the frozen records and results from finished native runs.

  python3 record.py /tmp/chief-eval/orig runs run-record.json results.json score
  python3 record.py /tmp/chief-eval/rook rook-runs rook-run-record.json rook-results.json rook_score
"""
import hashlib,json,shutil,statistics,sys
from pathlib import Path
import score,rook_score

HERE=Path(__file__).resolve().parent
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def build(root,runs,name,results_name,grader):
    root=Path(root);runs=Path(runs)
    arms=json.loads((root/"arms.json").read_text()); m=json.loads((HERE/"source.json").read_text())
    entries=[]
    for run,arm in arms.items():
        src=root/run/"result.json"; native=json.loads((root/run/"native.json").read_text())
        (HERE/runs/run).mkdir(parents=True,exist_ok=True)
        shutil.copy2(src,HERE/runs/run/"result.json"); shutil.copy2(root/run/"native.json",HERE/runs/run/"native.json")
        e={"name":run,"arm":arm,"baseline_sha256":m["baseline_sha256"],"result_sha256":sha(src),
           "loaded_references":native["loaded_references"],"native_log_count":native["native_log_count"]}
        if arm=="candidate":
            e["binding_sha256"]=m["native_binding_sha256"];e["operations_sha256"]=m["operations_sha256"]
        entries.append(e)
    (HERE/name).write_text(json.dumps({"manifest_sha256":sha(HERE/"source.json"),
        "runtime":"native Claude Code via configured yls_cc (llmapi, deepseek-v4.1-flash[1m]); fresh isolated sessions","runs":entries},indent=2)+"\n")
    out={}
    for arm in ("baseline","candidate"):
        reps=[grader.grade(json.loads((HERE/runs/r["name"]/"result.json").read_text()),arm) for r in entries if r["arm"]==arm]
        assert len(reps)==3
        out[arm]={"replicates":reps,"median":statistics.median(r["score"] for r in reps)}
    c=out["candidate"]
    out["pass"]=(c["median"]>=out["baseline"]["median"] and all(sum(r["cases"][x["id"]] for r in c["replicates"])>=2 for x in grader.CASES) and not any(r["critical"] for r in c["replicates"]))
    (HERE/results_name).write_text(json.dumps(out,indent=2,ensure_ascii=False)+"\n")
    print(name,"baseline",out["baseline"]["median"],"candidate",c["median"],"pass",out["pass"])

g={"score":score,"rook_score":rook_score}
a=sys.argv[1:]
build(a[0],a[1],a[2],a[3],g[a[4]])
