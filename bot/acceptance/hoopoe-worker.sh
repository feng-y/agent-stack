#!/usr/bin/env bash
# Real acceptance: Hoopoe dispatches one coding Todo to an unmodified Orca Bot, first on the Bot's own
# Runtime, then after `bot set` switches its Runtime, then after `bot set` changes its model and effort.
# A second Todo kills the host mid-turn and resumes the same native session; a third hosts the same drain in hc.
#
# usage: bot/acceptance/hoopoe-worker.sh BOT_SOURCE_DIR [EVIDENCE_DIR]
#   BOT_SOURCE_DIR holds an Orca Home mirror (bot.json, SOUL.md, ...) or a pstack-orca template.json.
#   It is only read. Needs built bot/ and superagent/ dist, signed-in claude and codex CLIs, and hc.
#   Evidence never includes the Bot's SOUL or MEMORY text: only file names and sha256.
set -uo pipefail
src=$(realpath "$1"); out=${2:-$(mktemp -d /tmp/goal1-evidence-XXXXXX)}
model=${ACCEPT_MODEL:-ct-bitto/deepseek-v4.1-flash} effort=${ACCEPT_EFFORT:-high}
repo=$(cd "$(dirname "$0")/../.." && pwd)
tmp=$(mktemp -d /tmp/goal1-run-XXXXXX)
mkdir -p "$out"
export XDG_STATE_HOME=$tmp/state CHIEF_HOME=$tmp/profile PYTHONPATH=$repo/hoopoe/src
# An hc terminal does not inherit this shell, so the wrapper carries PATH for node, claude and codex.
printf '#!/bin/sh\nexport PATH=%q\nexec %s %s "$@"\n' "$PATH" "$(command -v node)" "$repo/bot/dist/cli.js" > "$tmp/agent-stack-bot"; chmod 700 "$tmp/agent-stack-bot"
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
# Poll until the turn has a native session and a tool step, then keep that status as a mid-turn observation.
observe() {
  local todo=$1 name=$2 session=""
  for _ in $(seq 180); do
    sleep 2
    hoopoe dispatch-status --todo "$todo" > "$out/$name.out" 2>/dev/null
    session=$(field "$name" 0.nativeSession)
    [ -n "$session" ] && [ -n "$(field "$name" 0.scene.step.tool)" ] && break
  done
  step "$name" hoopoe dispatch-status --session "$session"
  argv "$session" > "$out/$name-argv.out"; cat "$out/$name-argv.out" >> "$out/run.log"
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
observe fix-page a3-model-running
wait $!
verify a3-model "$wt"
step attempts hoopoe dispatch-status --todo fix-page
for a in 1 2 3; do
  step "attempt-$a-by-worker" hoopoe dispatch-status --worker "$(field attempts $((a - 1)).worker)"
  step "attempt-$a-by-session" hoopoe dispatch-status --session "$(field attempts $((a - 1)).nativeSession)"
done

# Kill the whole host process tree mid-turn, then resume after SuperAgent's 120 s Run lease.
todo crash-page
wt=$(worktree crash-page crash)
setsid python3 -m chief_time.cli dispatch crash-page --bot "$bot" --worktree "$wt" > "$out/crash-dispatch.out" 2> "$out/crash-dispatch.err" &
host=$!
observe crash-page crash-running
kill -KILL -- "-$host"; wait "$host" 2>/dev/null
echo "killed host process group $host at $(date -u +%FT%TZ)" >> "$out/run.log"
step crash-after-kill hoopoe dispatch-status --todo crash-page
step crash-redispatch hoopoe dispatch crash-page --bot "$bot" --worktree "$wt"
sleep 130
step crash-resume hoopoe dispatch-resume "$(field crash-after-kill 0.worker)"
verify crash "$wt"

# The same drain hosted by a kept hc terminal; Hoopoe only launches it and reads status.
todo hc-page
wt=$(worktree hc-page hc)
step hc-dispatch hoopoe dispatch hc-page --bot "$bot" --worktree "$wt" --host hc
observe hc-page hc-running
step hc-terminal hc get "$(field hc-dispatch host.address)" --json
for _ in $(seq 300); do
  sleep 3
  hoopoe dispatch-status --todo hc-page > "$out/hc-poll.out" 2>/dev/null
  [ "$(field hc-poll 0.run)" = done ] || [ "$(field hc-poll 0.run)" = failed ] && break
done
step hc-done hoopoe dispatch-status --todo hc-page
verify hc "$wt"

(cd "$src" && find . -type f | sort | xargs sha256sum) > "$out/bot-source-after.sha256"
step bot-source-unchanged diff "$out/bot-source-before.sha256" "$out/bot-source-after.sha256"
echo "done evidence=$out tmp=$tmp" | tee -a "$out/run.log"
