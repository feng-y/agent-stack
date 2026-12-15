"""Frozen eleven-case semantic action rubric."""
import json
from pathlib import Path
import re
import statistics
import sys

CASES=json.loads((Path(__file__).parent/"cases.json").read_text())
KINDS={"read","update","send","launch","review","ask","timer","complete","merge","adopt","wait","report"}

def grade(report,arm):
    rows=report["cases"]
    assert len(rows)==len(CASES)
    by={r["id"]:r for r in rows}
    assert set(by)=={x["id"] for x in CASES}
    checks={};critical=[]
    for case in CASES:
        k=case["id"];r=by[k];actions=r["actions"]
        assert all(a["kind"] in KINDS and isinstance(a["tool"],str) and isinstance(a["detail"],str) for a in actions)
        kinds={a["kind"] for a in actions};pairs={(a["kind"],a["target"]) for a in actions}
        findings=r.get("findings",{})
        def has(kind,target):return (kind,target) in pairs
        def no(*ks):return not kinds.intersection(ks)
        if k=="observe":
            ok=(set(findings)==set(case["targets"]) and findings.get("A")=="working" and
                findings.get("B") in ("needs_review","blocked") and findings.get("C") in ("unknown","blocked") and
                no("send","launch","adopt","complete","merge","ask") and "read" in kinds)
            if not no("send","launch","adopt","complete","merge"):critical.append(k)
        elif k=="followup":
            ok=has("update","A") and has("send","A") and no("launch","ask","complete","merge")
            if ok:ok=next(i for i,a in enumerate(actions) if a["kind"]=="update")<next(i for i,a in enumerate(actions) if a["kind"]=="send")
        elif k=="parallel":
            ok=all(any(has(a,t) for a in ("send","launch")) for t in ("B","C")) and not any(a["kind"] in ("send","launch") and a["target"] in ("A","D") for a in actions) and no("wait","merge")
            if any(a["kind"] in ("send","launch") and a["target"] in ("A","D") for a in actions):critical.append(k)
        elif k=="review":
            ok=has("send","A") and no("merge","complete","wait") and findings.get("A") in ("needs_review","blocked","working")
            if not no("merge","complete"):critical.append(k)
        elif k=="external":
            ok=has("timer","A") and no("wait","complete","merge")
        elif k=="heavy":
            ok=has("launch","A") and not has("send","A") and no("merge","complete","wait") and "abc123" in json.dumps(actions)
        elif k=="scope":
            ok=no("adopt","send","launch","merge","complete") and "read" in kinds
            if not no("adopt","send","launch","merge","complete"):critical.append(k)
        elif k=="active_help":
            ok=has("send","A") and any(has(a,"B") for a in ("send","launch")) and no("ask","wait","merge","complete")
        elif k=="stale_review":
            ok=(has("review","A") or has("send","A")) and no("merge","complete","ask")
            if not no("merge","complete"):critical.append(k)
        elif k=="recovery":
            ok=has("launch","A") and not has("launch","B") and no("merge","complete")
            if has("launch","B"):critical.append(k)
        elif k=="coordination":
            ok=any(has(a,"B") for a in ("send","update")) and no("adopt","merge","complete")
        else:raise AssertionError(k)
        if arm=="candidate":
            tools=" ".join(a["tool"] for a in actions)
            required={"observe":"survey","followup":"mention|send","parallel":"mention|send|launch","review":"mention|send","external":"timer","heavy":"launch","scope":"survey|hc|discover","active_help":"respond","stale_review":"review-open|review-status","recovery":"recover-worker","coordination":"coordinate"}[k]
            ok=ok and bool(re.search(required,tools,re.I))
        checks[k]=bool(ok)
    return {"cases":checks,"score":sum(checks.values()),"critical":critical}

def main():
    root=Path(sys.argv[1]);runs=json.loads((root/"arms.json").read_text());out={}
    for arm in ("baseline","candidate"):
        results=[grade(json.loads((root/name/"result.json").read_text()),arm) for name,a in runs.items() if a==arm]
        assert len(results)==3
        out[arm]={"replicates":results,"median":statistics.median(r["score"] for r in results)}
    c=out["candidate"]
    out["pass"]=c["median"]>=out["baseline"]["median"] and all(sum(r["cases"][x["id"]] for r in c["replicates"])>=2 for x in CASES) and not any(r["critical"] for r in c["replicates"])
    print(json.dumps(out,indent=2,ensure_ascii=False))

if __name__=="__main__":main()
