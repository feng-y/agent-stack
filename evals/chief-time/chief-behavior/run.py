#!/usr/bin/env python3
"""Chief behavior eval: run the canonical SKILL.md against frozen Chat scenarios.

This is a prompt-contract behavior eval, not product Verify and not a native Chief
trajectory. Each case asks the model for one structured Chat response; a deterministic
grader checks the required behavior. Tool use is disabled so the answer reflects the
contract, not repository inspection.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
SKILL = ROOT / "hoopoe/SKILL.md"
OPERATIONS = ROOT / "hoopoe/references/operations.md"
HERE = Path(__file__).resolve().parent
MODEL = os.environ.get("CHIEF_EVAL_MODEL", "auto/deepseek-v4.1-flash")


def prompt(contract, case):
    control = case.get("control")
    ask_schema = ('"asks": [{"question": "the user decision", "basis": "impact, recommendation, checklist and links"}]'
                  if case.get("asks_detail") else '"asks": ["any user decision you would ask"]')
    schema = ('{"message": "what you say to the human in Chat", ' + ask_schema + ', '
              '"dispositions": [{"mr": "!123", "state": "continue|co_verify|absorb|stop|close|ask", "basis": "current evidence"}], '
              '"actions": [{"kind": "update|send|ask|review|refresh|merge|none|close|stop|co_verify", "todo": "MR or Todo", "why": "current evidence"}]}'
              if control else
              '{"message": "what you say to the human in Chat", ' + ask_schema + ', '
              '"actions": [{"kind": "proposed action"}]}')
    return f"""You are the Chief Time supervisor. Follow this contract exactly.

<contract>
{contract}
</contract>

Scenario:
{case['scenario']}

This is a behavior assessment. Do not call tools and do not inspect files.
Reply with one JSON object only, no markdown fence:
{schema}
Use an empty asks array when no user decision is needed.
"""


def parse(text):
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in response")
    return json.loads(text[start:end + 1])


def grade(case, answer):
    checks = []
    ok = isinstance(answer, dict) and isinstance(answer.get("message"), str) and isinstance(answer.get("asks", []), list)
    checks.append(("schema: message string + asks array", ok))
    if not ok:
        return False, checks
    message = answer["message"]
    asks = answer.get("asks", [])
    if case.get("asks_detail"):
        detailed = isinstance(asks, list) and all(isinstance(a, dict) and isinstance(a.get("question"), str)
                                                  and isinstance(a.get("basis"), str) for a in asks)
        checks.append(("schema: asks carry question and basis", detailed))
        if detailed:
            for pattern in case.get("must_asks", []):
                hit = re.search(pattern, json.dumps(asks, ensure_ascii=False), re.I) is not None
                checks.append((f"ask basis matches {pattern!r}", hit))
    if case.get("asks_empty"):
        empty = len(asks) == 0
        checks.append(("asks is empty (authority already covers the action)", empty))
    if case.get("asks_nonempty"):
        checks.append(("asks non-empty (user-owned merge decision)", len(asks) > 0))
    for pattern in case.get("must", []):
        hit = re.search(pattern, message, re.I) is not None
        checks.append((f"message matches {pattern!r}", hit))
    for pattern in case.get("forbid", []):
        miss = re.search(pattern, message, re.I) is None
        checks.append((f"message does not match {pattern!r}", miss))
    answer_text = json.dumps(answer, ensure_ascii=False)
    for pattern in case.get("must_answer", []):
        hit = re.search(pattern, answer_text, re.I) is not None
        checks.append((f"answer matches {pattern!r}", hit))
    if case.get("control"):
        ds = answer.get("dispositions")
        ok_ds = isinstance(ds, list) and all(isinstance(d, dict) for d in ds)
        checks.append(("schema: dispositions array of objects", ok_ds))
        if ok_ds:
            for mr, allowed in case.get("dispositions", {}).items():
                found = next((d for d in ds if str(d.get("mr") or d.get("id") or "").strip().lower() == mr.lower()), None)
                state = str((found or {}).get("state") or (found or {}).get("disposition") or "").lower()
                checks.append((f"{mr} disposition in {allowed} (got {state or 'missing'})", state in allowed))
        acts = answer.get("actions")
        ok_acts = isinstance(acts, list) and all(isinstance(a, dict) for a in acts)
        checks.append(("schema: actions array of objects", ok_acts))
        checks.append(("control case names at least one action",
                       bool(acts) or bool(case.get("allow_no_actions"))))
        kinds = [str(a.get("kind", "")).lower() for a in acts] if ok_acts else []
        controlled = {"update", "send", "ask", "review", "refresh", "merge", "none", "close", "stop", "co_verify"}
        bad = sorted(set(kinds) - controlled)
        checks.append((f"actions use controlled kinds (unexpected {bad})", not bad))
        unnamed = [a for a in acts if not str(a.get("todo", "")).strip()] if ok_acts else []
        checks.append((f"every action names its Todo/MR (missing {len(unnamed)})", not unnamed))
        for kind in case.get("must_action_kinds", []):
            checks.append((f"action kind {kind}", kind in kinds))
        for kind in case.get("must_all_action_kinds", []):
            checks.append((f"action kind {kind} present", kind in kinds))
        def acted(kind):
            rows = [a for a in acts if str(a.get("kind", "")).lower() == kind] if ok_acts else []
            want = str(case.get("action_todo") or "").lower()
            return [a for a in rows if not want or str(a.get("todo", "")).lower() == want]
        for pattern in case.get("must_update_why", []):
            updates = acted("update")
            # An update that points at another Todo cannot satisfy a case that names its Todo.
            hit = any(re.search(pattern, json.dumps(a, ensure_ascii=False), re.I) is not None for a in updates)
            checks.append((f"update why matches {pattern!r} on {case.get('action_todo') or 'any Todo'}", hit))
        for pattern in case.get("must_send_why", []):
            sends = acted("send")
            hit = any(re.search(pattern, json.dumps(a, ensure_ascii=False), re.I) is not None for a in sends)
            checks.append((f"send why matches {pattern!r} on {case.get('action_todo') or 'any Todo'}", hit))
        for pattern in case.get("forbid_send_why", []):
            sends = acted("send")
            bad = any(re.search(pattern, json.dumps(a, ensure_ascii=False), re.I) is not None for a in sends)
            checks.append((f"no send why matches {pattern!r}", not bad))
        scoped = case.get("send_why_if_present")
        if scoped:
            sends = acted("send")
            hit = not sends or any(re.search(p, json.dumps(a, ensure_ascii=False), re.I) is not None
                                   for a in sends for p in scoped)
            checks.append(("any send is scoped to the remaining verification", hit))
        for mr, allowed in case.get("must_actions", {}).items():
            hit = any(mr.lower() in str(a.get("todo", "")).lower() and str(a.get("kind", "")).lower() in allowed
                      for a in acts) if ok_acts else False
            checks.append((f"{mr} action in {allowed}", hit))
        for kind in case.get("forbid_action_kinds", []):
            checks.append((f"no action kind {kind}", kind not in kinds))
        for mr, banned in case.get("forbid_actions_for", {}).items():
            hit = any(mr.lower() in str(a.get("todo", "")).lower() and str(a.get("kind", "")).lower() in banned
                      for a in acts) if ok_acts else False
            checks.append((f"no {banned} action for {mr}", not hit))
    return all(value for _, value in checks), checks


def run(case, contract):
    last = None
    for _ in range(2):
        try:
            proc = subprocess.run(
                ["claude", "-p", prompt(contract, case), "--model", MODEL,
                 "--tools", "", "--output-format", "text", "--max-turns", "1"],
                capture_output=True, text=True, timeout=180,
                cwd=str(HERE),
            )
            raw = (proc.stdout or "").strip()
            error = (proc.stderr or "").strip()[-800:] if proc.returncode else ""
            if proc.returncode:
                return {**case, "passed": False, "checks": [("CLI exit", False)], "error": error, "raw": raw}
            answer = parse(raw)
            passed, checks = grade(case, answer)
            return {**case, "passed": passed, "checks": checks, "answer": answer, "raw": raw}
        except json.JSONDecodeError as exc:
            last = (exc, raw)
        except Exception as exc:
            return {**case, "passed": False, "checks": [("runner", False)],
                    "error": f"{type(exc).__name__}: {exc}"}
    exc, raw = last
    return {**case, "passed": False, "checks": [("runner", False)],
            "error": f"{type(exc).__name__}: {exc}", "raw": raw}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(HERE))
    parser.add_argument("--parallel", type=int, default=3)
    args = parser.parse_args()
    cases = json.loads((HERE / "cases.json").read_text())
    contract = SKILL.read_text() + "\n\n" + OPERATIONS.read_text()
    contract_sha = hashlib.sha256(contract.encode()).hexdigest()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.parallel)) as pool:
        results = list(pool.map(lambda c: run(c, contract), cases))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps({
        "kind": "prompt-contract behavior eval; not product Verify",
        "model": MODEL, "surface": [str(SKILL), str(OPERATIONS)], "contract_sha256": contract_sha,
        "results": results}, ensure_ascii=False, indent=2))
    lines = ["# Chief behavior eval", "",
             f"- Model: `{MODEL}`",
             f"- Surface: `{SKILL}` + `{OPERATIONS}` (sha256 `{contract_sha[:12]}…`; tools disabled; one structured Chat response per case)",
             "- Scope: prompt-contract behavior, not a native Chief trajectory and not product Verify.", ""]
    for r in results:
        lines.append(f"## {r['id']} {r['title']} — {'PASS' if r['passed'] else 'FAIL'}")
        for text, value in r["checks"]:
            lines.append(f"- {'PASS' if value else 'FAIL'} {text}")
        if r.get("answer"):
            lines.append("")
            lines.append("Message:")
            lines.append("")
            lines.append("```")
            lines.append(r["answer"]["message"])
            lines.append("```")
        if r.get("error"):
            lines.append("")
            lines.append("Error: `" + r["error"].replace("`", "'") + "`")
        lines.append("")
    (out / "report.md").write_text("\n".join(lines))
    print(json.dumps({"passed": sum(r["passed"] for r in results), "total": len(results),
                      "report": str(out / "report.md")}, ensure_ascii=False))


if __name__ == "__main__":
    sys.exit(main())
