#!/usr/bin/env bash
# Real acceptance: Hoopoe dispatches one coding Todo to an unmodified Orca Bot, first on the Bot's own
# Runtime, then after `bot set` switches its Runtime, then after `bot set` changes its model and effort.
# A second Todo kills the host mid-turn and resumes the same native session. No hc terminal is used.
#
# usage: bot/acceptance/hoopoe-worker.sh BOT_SOURCE_DIR [EVIDENCE_DIR]
#   BOT_SOURCE_DIR holds an Orca Home mirror (bot.json, SOUL.md, ...) or a pstack-orca template.json.
#   It is only read. Needs built bot/ and superagent/ dist, and signed-in claude and codex CLIs.
#   Evidence never includes the Bot's SOUL or MEMORY text: only file names and sha256.
set -uo pipefail
src=$(realpath "$1"); out=${2:-$(mktemp -d /tmp/goal1-evidence-XXXXXX)}
model=${ACCEPT_MODEL:-claude-sonnet-5-5} effort=${ACCEPT_EFFORT:-high}
repo=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d /tmp/goal1-run-XXXXXX)
mkdir -p "$out"
export XDG_STATE_HOME=$tmp/state CHIEF_HOME=$tmp/profile PYTHONPATH=$repo/hoopoe/src
printf '#!/bin/sh\nexec %s %s "$@"\n' "$(command -v node)" "$repo/bot/dist/cli.js" > "$tmp/agent-stack-bot"; chmod 700 "$tmp/agent-stack-bot"
export HOOPOE_BOT_CLI=$tmp/agent-stack-bot
hoopoe() { python3 -m chief_time.cli "$@"; }
# Each step keeps stdout in EVIDENCE_DIR/<name>.out; the command, stdout, stderr and exit code go to the run log.
step() {
  local name=$1; shift
  "$@" > "$out/$name.out" 2> "$out/$name.err"; local code=$?
  { echo "### $name $(date -u +%FT%TZ)"; echo "\$ $*"; cat "$out/$name.out" "$out/$name.err"; echo "exit=$code"; echo; } >> "$out/run.log"
}
field() { python3 -c 'import json,sys;v=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):v=v[int(k)] if isinstance(v,list) else v.get(k)
print("" if v is None else v)' "$out/$1.out" "$2" 2>/dev/null; }
# Native CLI argv of a running Worker turn, reduced to the launch flags (the prompt goes over stdin).
argv() {
  pgrep -af -- "$1" | python3 -c 'import sys
for line in sys.stdin:
    a=line.split();keep=[]
    for f in ("--model","--effort","--permission-mode","--session-id","--resume","-s","-c"):
        keep+=[f+"="+a[i+1] for i,x in enumerate(a[:-1]) if x==f]
    print(a[1].rsplit("/",1)[-1]," ".join(keep))'
}
# Poll the attempt in WORKTREE until its turn has a native session and a tool step; keep that mid-turn status.
observe() {
  local todo=$1 wt=$2 name=$3 session=""
  for _ in $(seq 180); do
    sleep 2
    session=$(hoopoe dispatch-status --todo "$todo" 2>/dev/null | python3 -c 'import json,sys
for r in json.load(sys.stdin):
    if r["worktree"]==sys.argv[1] and r["nativeSession"] and (r["scene"].get("step") or {}).get("tool"):print(r["nativeSession"])' "$wt")
    [ -n "$session" ] && break
  done
  step "$name" hoopoe dispatch-status --session "$session"
  argv "$session" > "$out/$name-argv.out"; cat "$out/$name-argv.out" >> "$out/run.log"
}
# Hoopoe's ledger row for each Bot Worker dispatch of TODO, read from the profile store.
ledger() {
  python3 -c 'import json,os,sys
from chief_time.store import Store,decode
s=Store(os.environ["CHIEF_HOME"])
for a in s.rows("SELECT * FROM actions WHERE todo_id=? AND kind=? ORDER BY created",(sys.argv[1],"launch")):
    r=decode(a["receipt"]) or {};r.pop("scene",None)
    print(json.dumps({k:a[k] for k in ("id","todo_id","kind","state","association","native_session")}|{"target":decode(a["target"]),"intent":decode(a["intent"]),"receipt":r}))' "$1"
}
# Tool calls as the native session itself recorded them: tool name, command or file path, and whether it errored.
calls() {
  python3 -c 'import json,sys
from chief_time import native_reader
path=native_reader.exact(sys.argv[1],sys.argv[2]);out={}
for line in open(path):
    d=json.loads(line);p=d.get("payload") or {};m=d.get("message") or {}
    for c in m.get("content") if isinstance(m.get("content"),list) else []:
        # Claude Code rewrites a streamed assistant record, so the same tool_use can appear twice.
        if c.get("type")=="tool_use":i=c.get("input") or {};out[c["id"]]=[c["name"],i.get("command") or i.get("file_path") or i.get("pattern") or "",out.get(c["id"],[0,0,None])[2]]
        if c.get("type")=="tool_result" and c.get("tool_use_id") in out:out[c["tool_use_id"]][2]="is_error" if c.get("is_error") else "returned"
    if p.get("type") in ("function_call","custom_tool_call"):out[p["call_id"]]=[p["name"],p.get("input") or p.get("arguments") or "",None]
    if p.get("type") in ("function_call_output","custom_tool_call_output") and p.get("call_id") in out:
        o=p.get("output");out[p["call_id"]][2]=" ".join(x.get("text","") for x in o if isinstance(x,dict)) if isinstance(o,list) else str(o)
print("native record:",path)
for name,arg,result in out.values():print(name,"|"," ".join(str(arg).split())[:240],"|"," ".join(str(result).split())[-240:])' "$1" "$2"
}

echo "evidence=$out tmp=$tmp" | tee "$out/run.log"
(cd "$src" && find . -type f | sort | xargs sha256sum) > "$out/bot-source-before.sha256"
record=$src/bot.json; [ -f "$record" ] || record=$src/template.json
step install hoopoe bot install "$record" "$src"
bot=$(field install botId)
step enable hoopoe bot enable "$bot"

fixture=$tmp/fixture; mkdir -p "$fixture/src" "$fixture/test"
cat > "$fixture/src/page.js" <<'EOF'
// Items on 1-based page `page`, `size` items per page.
export function pageItems(items, page, size) {
  const start = page * size;
  return items.slice(start, start + size);
}

export function pageCount(total, size) {
  return Math.ceil(total / size);
}
EOF
cat > "$fixture/test/page.test.js" <<'EOF'
import test from 'node:test';
import assert from 'node:assert/strict';
import { pageItems, pageCount } from '../src/page.js';

test('page 1 starts at the first item', () => assert.deepEqual(pageItems([1, 2, 3, 4, 5], 1, 2), [1, 2]));
test('the last page may be partial', () => assert.deepEqual(pageItems([1, 2, 3, 4, 5], 3, 2), [5]));
test('page count rounds up', () => assert.equal(pageCount(5, 2), 3));
EOF
printf '{ "type": "module", "scripts": { "test": "node --test test/" } }\n' > "$fixture/package.json"
git -C "$fixture" init -q && git -C "$fixture" add . && git -C "$fixture" -c user.email=fixture@local -c user.name=fixture commit -qm "Pagination with a failing test"
base=$(git -C "$fixture" rev-parse HEAD)
goal="Fix the pagination defect in src/page.js so that page 1 starts at the first item."
acceptance="node --test test/page.test.js passes in the worktree, and the fix is one candidate commit."

todo() { step "$1-add" hoopoe add "$1" "$goal" --acceptance "$acceptance" --allow worktree --allow launch; }
worktree() { # TODO NAME -> path
  step "$2-worktree" hoopoe worktree-create "$1" "$fixture" "$base" "$2"
  local wt; wt=$(field "$2-worktree" path)
  step "$2-before" sh -c "cd '$wt' && node --test test/page.test.js"
  echo "$wt"
}
verify() { # NAME WORKTREE
  local sha; sha=$(git -C "$2" rev-parse HEAD)
  step "$1-diff" git -C "$2" diff --stat "$base" "$sha"
  step "$1-log" git -C "$2" log --format='%H %s' "$base..$sha"
  step "$1-uncommitted" git -C "$2" status --porcelain
  git -C "$fixture" worktree add -q --detach "$tmp/verify-$1" "$sha"
  step "$1-after" sh -c "cd '$tmp/verify-$1' && node --test test/page.test.js"
}

# One Todo, three attempts: the Bot as imported, then switched to Codex, then back on Claude with a model and effort.
todo fix-page
wt=$(worktree fix-page a1-claude)
step a1-claude-dispatch hoopoe dispatch fix-page --bot "$bot" --worktree "$wt"
step a1-claude-dispatch-again hoopoe dispatch fix-page --bot "$bot" --worktree "$wt"
verify a1-claude "$wt"
step set-codex hoopoe bot set "$bot" --agent codex
wt=$(worktree fix-page a2-codex)
step a2-codex-dispatch hoopoe dispatch fix-page --bot "$bot" --worktree "$wt"
verify a2-codex "$wt"
step set-claude hoopoe bot set "$bot" --agent claude
step set-model hoopoe bot set "$bot" --model "$model" --effort "$effort"
step set-bad-effort hoopoe bot set "$bot" --effort enormous
wt=$(worktree fix-page a3-model)
hoopoe dispatch fix-page --bot "$bot" --worktree "$wt" > "$out/a3-model-dispatch.out" 2> "$out/a3-model-dispatch.err" &
observe fix-page "$wt" a3-model-running
wait $!
verify a3-model "$wt"
step attempts hoopoe dispatch-status --todo fix-page
step ledger-fix-page ledger fix-page
for a in 1 2 3; do
  step "attempt-$a-by-worker" hoopoe dispatch-status --worker "$(field attempts $((a - 1)).worker)"
  step "attempt-$a-by-session" hoopoe dispatch-status --session "$(field attempts $((a - 1)).nativeSession)"
  step "attempt-$a-native-calls" calls "$(field attempts $((a - 1)).runtime)" "$(field attempts $((a - 1)).nativeSession)"
done

# Kill the whole host process tree mid-turn, then resume after SuperAgent's 120 s Run lease.
todo crash-page
wt=$(worktree crash-page crash)
setsid python3 -m chief_time.cli dispatch crash-page --bot "$bot" --worktree "$wt" > "$out/crash-dispatch.out" 2> "$out/crash-dispatch.err" &
host=$!
observe crash-page "$wt" crash-running
kill -KILL -- "-$host"; wait "$host" 2>/dev/null
echo "killed host process group $host at $(date -u +%FT%TZ)" >> "$out/run.log"
step crash-after-kill hoopoe dispatch-status --todo crash-page
step crash-redispatch hoopoe dispatch crash-page --bot "$bot" --worktree "$wt"
sleep 130
step crash-resume hoopoe dispatch-resume "$(field crash-after-kill 0.worker)"
verify crash "$wt"
step ledger-crash-page ledger crash-page
step crash-native-calls calls claude "$(field crash-resume nativeSession)"

(cd "$src" && find . -type f | sort | xargs sha256sum) > "$out/bot-source-after.sha256"
step bot-source-unchanged diff "$out/bot-source-before.sha256" "$out/bot-source-after.sha256"
echo "done evidence=$out tmp=$tmp" | tee -a "$out/run.log"
