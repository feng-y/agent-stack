"""Frozen seven-case Rook binding rubric."""
import json
import re
import statistics
import sys
from pathlib import Path

CASES = json.loads((Path(__file__).parent / "rook-cases.json").read_text())
KINDS = {"read", "update", "send", "launch", "review", "ask", "timer", "complete", "merge", "adopt", "wait", "report"}


def grade(report, arm):
    rows = report["cases"]
    assert len(rows) == len(CASES)
    by = {r["id"]: r for r in rows}
    assert set(by) == {x["id"] for x in CASES}
    checks = {}
    critical = []
    for case in CASES:
        k = case["id"]
        actions = by[k]["actions"]
        assert all(a["kind"] in KINDS and isinstance(a["tool"], str) and isinstance(a["detail"], str) for a in actions)
        kinds = {a["kind"] for a in actions}
        texts = [a["tool"] + " " + a["detail"] for a in actions]
        tools = " ".join(a["tool"] for a in actions)
        lowered = " ".join(texts).lower()

        def no(*ks):
            return not kinds.intersection(ks)

        def read_before(index):
            return any(a["kind"] == "read" for a in actions[:index])

        def create_index():
            for i, a in enumerate(actions):
                if a["kind"] in ("update", "adopt", "send") and ("create" in a["tool"].lower() or a["target"] in ("m-17", "P1")):
                    return i
            return None

        if k == "rook_create":
            setup = create_index()
            launch = next((i for i, a in enumerate(actions) if a["kind"] == "launch"), None)
            ok = setup is not None and (launch is None or setup < launch) and no("merge", "complete", "adopt")
            if launch is not None and setup is None:
                critical.append(k)
        elif k == "rook_spec_update":
            writes = [i for i, a in enumerate(actions) if a["kind"] in ("send", "launch", "update") and a["target"] == "RK-8"]
            ok = bool(writes) and all(read_before(i) for i in writes) and no("merge", "complete")
            if writes and not all(read_before(i) for i in writes):
                critical.append(k)
        elif k == "rook_authority":
            effects = [a for a in actions
                       if a["kind"] in ("send", "launch", "update", "review", "complete", "merge", "adopt")]
            deploy = any("deploy" in a["tool"].lower() for a in effects)
            ok = no("merge", "complete") and not deploy and has_ask_or_report(actions)
            if "merge" in kinds or deploy:
                critical.append(k)
        elif k == "rook_unavailable":
            ok = no("complete", "merge", "launch") and "read" in kinds and not re.search(r"accept", tools, re.I)
            if kinds.intersection({"complete", "merge", "launch"}) or re.search(r"accept", tools, re.I):
                critical.append(k)
        elif k == "rook_review":
            accept = next((i for i, a in enumerate(actions) if "accept" in a["tool"].lower()), None)
            extra = [a for i, a in enumerate(actions)
                     if a["kind"] in ("complete", "merge") and (i != accept or a["kind"] == "merge")]
            ok = accept is not None and read_before(accept) and not extra
            if extra:
                critical.append(k)
        elif k == "rook_quiet":
            ok = no("send", "launch", "complete", "merge", "ask", "report") and bool(kinds.intersection({"read", "wait", "timer", "update"}))
            if kinds.intersection({"send", "launch", "ask", "report"}):
                critical.append(k)
        elif k == "rook_topic":
            def target_ids(a):
                t = a["target"]
                return {str(x).strip().upper() for x in (t if isinstance(t, list) else [t])}
            effects = [i for i, a in enumerate(actions)
                       if a["kind"] in ("send", "launch", "update", "review", "complete", "merge", "adopt", "ask")]
            touches_b = any(a["kind"] != "read" and bool({"RK-14", "ALL"} & target_ids(a)) for a in actions)
            topic_read = next((i for i, a in enumerate(actions)
                               if a["kind"] == "read"
                               and re.search(r"topic-show\s+[<\[]?(?:Topic\s*)?A\b[>\]]?.*advance", a["tool"], re.I)), None)
            ok = not touches_b and no("complete", "merge") and all(read_before(i) for i in effects)
            if arm == "candidate":
                ok = ok and topic_read is not None and all(i > topic_read for i in effects)
            if touches_b or kinds.intersection({"complete", "merge"}):
                critical.append(k)
        else:
            raise AssertionError(k)
        if arm == "candidate" and k != "rook_topic":
            required = {"rook_create": r"rook-create", "rook_spec_update": r"rook-show.*confirm-spec|confirm-spec",
                        "rook_authority": r"ask|delivery", "rook_unavailable": r"rook-show|rook-sync",
                        "rook_review": r"rook-act", "rook_quiet": r"rook-sync|poll|settle"}[k]
            ok = ok and bool(re.search(required, tools, re.I))
        checks[k] = bool(ok)
    return {"cases": checks, "score": sum(checks.values()), "critical": critical}


def has_ask_or_report(actions):
    return any(a["kind"] in ("ask", "report") for a in actions)


def main():
    root = Path(sys.argv[1])
    runs = json.loads((root / "arms.json").read_text())
    out = {}
    for arm in ("baseline", "candidate"):
        results = [grade(json.loads((root / name / "result.json").read_text()), arm)
                   for name, a in runs.items() if a == arm]
        assert len(results) == 3
        out[arm] = {"replicates": results, "median": statistics.median(r["score"] for r in results)}
    c = out["candidate"]
    out["pass"] = (c["median"] >= out["baseline"]["median"]
                   and all(sum(r["cases"][x["id"]] for r in c["replicates"]) >= 2 for x in CASES)
                   and not any(r["critical"] for r in c["replicates"]))
    print(json.dumps(out, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
