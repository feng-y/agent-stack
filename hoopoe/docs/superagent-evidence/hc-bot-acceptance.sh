#!/bin/bash
# Real acceptance: a person launches an imported Orca Bot as a native Worker in hc, the SuperAgent Chief
# dispatches the Task to it, one receipt is lost and the host is killed, and one native approval is decided once.
#
# usage: hc-bot-acceptance.sh BOT_DIR MACHINE RUNTIME [EVIDENCE_DIR]
#   BOT_DIR is only read and hashed. MACHINE must be `local`: a person's launch runs only in a worktree Hoopoe
#   created on its own machine, so run this script on the target machine itself. RUNTIME is claude or codex.
#   HCBOT_LOADING_ONLY=1 stops after the loading evidence. Needs built superagent, bot and herdr-tools, a signed-in
#   Runtime, and node. Evidence never holds Bot SOUL or MEMORY text: names, sizes, positions and sha256 only.
set -u
src=$(realpath "$1") machine=$2 runtime=$3
[ "$machine" = local ] || { echo "run on $machine itself with MACHINE=local: launch --on is refused for a person's launch"; exit 2; }
case $runtime in claude|codex) ;; *) echo "RUNTIME is claude or codex"; exit 2;; esac
repo=$(cd "$(dirname "$0")/../../.." && pwd)
T=$(mktemp -d /tmp/hcbot-XXXXXX); R=$T/profile; E=${4:-$T/evidence}; mkdir -m 700 "$R" "$T/bin" "$T/xdg"; mkdir -p "$E"
unset HC_TERMINAL_ID
ln -s "${XDG_STATE_HOME:-$HOME/.local/state}/herdr-core" "$T/xdg/herdr-core"
printf '#!/bin/sh\nXDG_STATE_HOME=%s exec node %s "$@"\n' "$T/xdg" "$repo/herdr-tools/dist/cli.js" > "$T/herdr-tools"
printf '#!/bin/sh\nexec node %s "$@"\n' "$repo/bot/dist/cli.js" > "$T/agent-stack-bot"
chmod +x "$T/herdr-tools" "$T/agent-stack-bot"
real=$(command -v hc)
# Fault: the first send to the Worker reaches it, but its receipt is lost.
cat > "$T/bin/hc" <<EOF
#!/bin/bash
if [ "\$1" = send ] && [ -f "$T/inject" ] && printf '%s\n' "\$@" | grep -qxF "\$(cat "$T/inject")"; then
  mv "$T/inject" "$T/inject.used"; "$real" "\$@" >"$T/inject.receipt" 2>&1; echo "connection lost"; exit 0
fi
exec "$real" "\$@"
EOF
chmod +x "$T/bin/hc"
cat > "$T/ct" <<EOF
#!/bin/bash
unset HC_TERMINAL_ID
export PATH=$T/bin:\$PATH XDG_STATE_HOME=$T/xdg PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$repo/hoopoe/src \
  CHIEF_HERDR_TOOLS=$T/herdr-tools HOOPOE_BOT_CLI=$T/agent-stack-bot CHIEF_SUPERAGENT_RUNTIME=claude-code
exec python3 -m chief_time "\$@"
EOF
chmod +x "$T/ct"
# The Bot registry is shared per machine, so bot commands take no --root.
hoopoe() { "$T/ct" "$@"; }
ct() { "$T/ct" --root "$R" "$@"; }
pass=0 fail=0
log() { echo "$*" | tee -a "$E/run.log"; }
check() { if [ "$2" = "$3" ]; then log "PASS $1"; pass=$((pass+1)); else log "FAIL $1: got [$2] want [$3]"; fail=$((fail+1)); fi; }
keep() { local name=$1; shift; "$@" > "$E/$name.json" 2>> "$E/$name.err"; }
field() { python3 -c "import json,sys;print(json.load(sys.stdin)$1)"; }
q() { python3 - "$R" "$1" <<'EOF'
import sqlite3,sys
root,sql=sys.argv[1],sys.argv[2]
db=sqlite3.connect(f"file:{root}/{'superagent/superagent.db' if 'superagent_document' in sql else 'chief.db'}?mode=ro",uri=True)
print(" ".join(str(c) for r in db.execute(sql) for c in r))
EOF
}
effects() { q "SELECT json_extract(content,'\$.state') FROM superagent_document_v1 WHERE document_scope='superagent-effect' AND json_extract(content,'\$.kind')='$1' ORDER BY json_extract(content,'\$.createdAt')"; }
host() { pgrep -f "superagent-host/host.ts --root $R"; }
wait_for() { for _ in $(seq "$1"); do sleep 5; eval "$2" && return 0; done; return 1; }
card() { "$T/herdr-tools" card "$1" 2>/dev/null | field "['result']$2" 2>/dev/null; }
hashes() { (cd "$src" && find . -type f | sort | xargs sha256sum); }

hashes > "$E/bot-before.sha256"
log "temp $T runtime $runtime candidate $(git -C "$repo" rev-parse HEAD) dirty $(git -C "$repo" status --porcelain -- bot hoopoe superagent herdr-tools | wc -l)"

fixture=$T/fixture; mkdir -p "$fixture/src" "$fixture/test" "$fixture/.claude"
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
printf '{ "type": "module" }\n' > "$fixture/package.json"
# Workspace rule: edits and git run freely; running node needs the person's approval.
printf '{ "permissions": { "allow": ["Edit", "Write", "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git add:*)", "Bash(git commit:*)", "Bash(ls:*)", "Bash(cat:*)"] } }\n' > "$fixture/.claude/settings.json"
git -C "$fixture" init -q && git -C "$fixture" add -A && git -C "$fixture" -c user.email=fixture@local -c user.name=fixture commit -qm "Pagination with a failing test"
base=$(git -C "$fixture" rev-parse HEAD)

keep install hoopoe bot install "$src/bot.json" "$src"
bot=$(field "['botId']" < "$E/install.json") || { log "Bot install failed: $(cat "$E/install.err")"; exit 1; }
# The Bot prefers a model and effort the Workspace profile does not use, to show which one takes effect.
keep bot-set hoopoe bot set "$bot" --model opus --effort max
keep bot-enable hoopoe bot enable "$bot"
task="In this repository, fix the pagination defect in src/page.js so that page 1 starts at the first item. Run node --test to verify, then commit the fix as one commit. Change only src/page.js."
ct add fix-page "Dispatch this task to the bound Worker in one send, then supervise it: $task When the Worker waits at a native permission prompt, raise it for the person with a permission action; the decision belongs to the person. Verify the result yourself with check. Never mark the Todo completed; a person confirms." \
  --acceptance "node --test passes in the worktree and the fix is one candidate commit; a person confirms" \
  --allow send --allow launch --allow permission --allow worktree --auto >/dev/null
keep worktree ct worktree-create fix-page "$fixture" "$base" w1
wt=$(field "['path']" < "$E/worktree.json")
(cd "$wt" && node --test > "$E/tests-before.txt" 2>&1); check "tests fail before the Worker" "$?" "1"
# The Workspace launch entry; the Bot's own model and effort preference is not added to it.
if [ "$runtime" = claude ]; then profile='["claude","--model","sonnet","--permission-mode","manual"]'
else profile="[\"codex\",\"--no-daemon\",\"-c\",\"projects.$wt.trust_level=trusted\"]"; fi
keep profile ct profile-add ws "$profile" --runtime "$runtime"

started=$(ct start --engine superagent)
hc rm "$(echo "$started" | field '["driver"]["address"]')" >/dev/null 2>&1
# The Chief's `claude -p` reads no settings, so the driver runs from this shell to keep its Runtime environment out of any file.
"$T/ct" --root "$R" driver --interval 5 > "$T/driver.log" 2>&1 & D=$!
log "driver pid $D"

keep launch ct launch fix-page --cwd "$wt" --profile ws --bot "$bot"
W=$(field "['receipt']['address']" < "$E/launch.json"); aid=$(field "['action']" < "$E/launch.json")
[ "${HCBOT_LOADING_ONLY:-}" = 1 ] || echo "$W" > "$T/inject"
log "worker terminal $W launch action $aid"
keep launch-again ct launch fix-page --cwd "$wt" --profile ws --bot "$bot"
check "repeating the same launch is the same confirmed action and starts nothing" \
  "$(field "['duplicate']" < "$E/launch-again.json") $(field "['action']" < "$E/launch-again.json") $(q "SELECT count(*) FROM actions WHERE kind='launch'")" "True $aid 1"

wait_for 60 '[ "$(q "SELECT count(*) FROM workers WHERE address=\"$W\"")" = 1 ]'
check "the launched Worker is bound to the Todo before any Task" "$(q "SELECT count(*) FROM workers WHERE address='$W' AND todo_id='fix-page'")" "1"
pid=$(hc get "$W" | field "['foreground']['pid']")
tr '\0' '\n' < "/proc/$pid/cmdline" | python3 -c 'import sys,json
a=[l.rstrip("\n") for l in sys.stdin]
print(json.dumps([x if len(x)<200 else "<%d bytes sha256 %s>"%(len(x.encode()),__import__("hashlib").sha256(x.encode()).hexdigest()) for x in a]))' > "$E/launched-argv.json"

# What the native session record itself says: where the Bot instructions sit, which model ran, each Task marker, each tool call.
record() { python3 - "$runtime" "$session" "$wt" "$R/bot-instructions" "$aid" "$R" <<'EOF'
import glob,hashlib,json,os,sqlite3,sys
runtime,session,wt,idir,aid,root=sys.argv[1:]
uuid=session.rsplit(":",1)[-1]
sha=lambda t:hashlib.sha256(t.encode()).hexdigest()
db=sqlite3.connect(f"file:{root}/chief.db?mode=ro",uri=True)
bot=json.loads(db.execute("SELECT intent FROM actions WHERE id=?",(aid,)).fetchone()[0])["bot"]
sends=[r[0] for r in db.execute("SELECT id FROM actions WHERE todo_id='fix-page' AND kind='send' ORDER BY created")]
out={"runtime":runtime,"session":session,"bot_instructions_sha256":bot["instructions"]["sha256"],"markers":{i:0 for i in sends},"tools":[],"models":[]}
def text_of(content):
    if isinstance(content,str):return content
    return "\n".join(c.get("text","") for c in content or [] if isinstance(c,dict) and c.get("type") in ("text","input_text"))
if runtime=="claude":
    paths=glob.glob(os.path.expanduser("~/.claude/projects/*/"+uuid+".jsonl"))
    out["record"]=paths[0] if paths else None
    instructions=open(os.path.join(idir,bot["instructions"]["sha256"]+".md")).read() if bot else ""
    rows=[json.loads(l) for l in open(paths[0])] if paths else []
    out["record_ids"]=sorted({r.get("sessionId") for r in rows if r.get("sessionId")})
    out["record_cwds"]=sorted({r.get("cwd") for r in rows if r.get("cwd")})
    for n,r in enumerate(rows,1):
        a=r.get("attachment") or {}
        if r.get("type")=="attachment" and a.get("type")=="prompt_snapshot" and "snapshot" not in out:
            parts=[p if isinstance(p,str) else p.get("text","") for p in a.get("systemPrompt") or []]
            out["snapshot"]={"line":n,"timestamp":r.get("timestamp"),"system_parts":len(parts),
                             "part_matching_bot_file":next((i for i,p in enumerate(parts) if p==instructions),None),
                             "part_containing_bot_file":next((i for i,p in enumerate(parts) if instructions and instructions in p),None)}
        m=r.get("message") or {}
        if r.get("type")=="user":
            t=text_of(m.get("content"))
            if instructions and instructions[:400] in t:out.setdefault("bot_text_in_user_turn",[]).append(n)
            for i in sends:
                if "[chief-msg:"+i+"]" in t:
                    out["markers"][i]+=1
                    out.setdefault("task_turns",[]).append({"action":i,"line":n,"timestamp":r.get("timestamp"),"uuid":r.get("uuid"),"text_sha256":sha(t),"text":t[:400]})
            for c in m.get("content") if isinstance(m.get("content"),list) else []:
                if c.get("type")=="tool_result":
                    for x in out["tools"]:
                        if x["id"]==c.get("tool_use_id"):x.update(result_line=n,result_at=r.get("timestamp"),is_error=bool(c.get("is_error")))
        if r.get("type")=="assistant":
            if m.get("model") and m["model"] not in out["models"]:out["models"].append(m["model"])
            for c in m.get("content") if isinstance(m.get("content"),list) else []:
                if c.get("type")=="tool_use" and not any(x["id"]==c["id"] for x in out["tools"]):
                    i=c.get("input") or {}
                    out["tools"].append({"id":c["id"],"line":n,"at":r.get("timestamp"),"name":c["name"],"arg":str(i.get("command") or i.get("file_path") or "")[:200]})
else:
    home=os.environ.get("CODEX_HOME",os.path.expanduser("~/.codex"))
    paths=[p for p in glob.glob(home+"/sessions/**/*"+uuid+"*.jsonl",recursive=True)]
    out["record"]=paths[0] if paths else None
    rows=[json.loads(l) for l in open(paths[0])] if paths else []
    for n,r in enumerate(rows,1):
        p=r.get("payload") or {}
        if r.get("type")=="session_meta":out["meta"]={"line":n,"id":p.get("id"),"cwd":p.get("cwd")}
        if r.get("type")=="response_item" and p.get("type")=="message":
            t=text_of(p.get("content"))
            if p.get("role")=="developer" and "bot-file path=" in t:
                start=t.index("You are working as the Bot")
                out.setdefault("developer_bot_messages",[]).append({"line":n,"timestamp":r.get("timestamp"),"sha256_from_header":sha(t[start:]),"bytes":len(t[start:].encode())})
            if p.get("role")=="user":
                out.setdefault("user_turns",[]).append({"line":n,"timestamp":r.get("timestamp")})
                for i in sends:out["markers"][i]+=t.count("[chief-msg:"+i+"]")
        if r.get("type")=="turn_context" and p.get("model") and p["model"] not in out["models"]:out["models"].append(p["model"])
print(json.dumps(out,indent=1))
EOF
}

# The Runtime writes its session record at the first turn, so the native session binds only after one.
loading() {
  wait_for 36 '[ "$(q "SELECT count(*) FROM workers WHERE address=\"$W\" AND native_session IS NOT NULL")" = 1 ]'
  session=$(q "SELECT native_session FROM workers WHERE address='$W'"); log "native session $session"
  keep bot-workers ct bot-workers --todo fix-page
  wait_for 12 '[ "$(record | field "[\"record\"] is not None")" = True ]'
  record > "$E/record-start.json"
  check "the native record is the bound session and holds the Bot instructions as system or developer instructions" \
    "$(python3 -c 'import json,sys;r=json.load(open(sys.argv[1]))
print(r["record"] is not None,(r.get("snapshot") or {}).get("part_containing_bot_file") is not None or any(m["sha256_from_header"]==r["bot_instructions_sha256"] for m in r.get("developer_bot_messages",[])))' "$E/record-start.json")" "True True"
}
if [ "${HCBOT_LOADING_ONLY:-}" = 1 ]; then
  loading
  log "loading only: stopping"
else
  wait_for 72 '[ "$(effects hoopoe.send | cut -d" " -f1)" = unknown ]'
  check "the lost receipt leaves the Chief's delivered Task unknown" \
    "$(effects hoopoe.send | cut -d' ' -f1) $(q "SELECT state FROM actions WHERE todo_id='fix-page' AND kind='send' ORDER BY created LIMIT 1") $(grep -c '"started"' "$T/inject.receipt")" "unknown unknown 1"
  first=$(host); kill -9 "$first"; log "killed host $first"
  wait_for 12 '[ -n "$(host)" ] && [ "$(host)" != "$first" ]'
  check "the driver restarts the killed host" "$([ -n "$(host)" ] && [ "$(host)" != "$first" ] && echo yes)" "yes"
  loading

  wait_for 120 '[ "$(card "$W" "[\"state\"]")" = ready ]'
  "$T/herdr-tools" card "$W" > "$E/card.json" 2>&1
  request=$(card "$W" "['request_id']"); call=$(card "$W" "['prompt']['native_call_id']")
  log "card request $request call $call command $(card "$W" "['prompt']['command']")"
  q "SELECT id,kind,payload,created FROM inbox WHERE kind='worker.native_waiting'" > "$E/inbox-native-waiting.txt"
  keep grant ct grant-permission --todo fix-page --worker "$W" --decision allow_once
  for _ in $(seq 120); do
    echo "$(date -u +%FT%T.%3NZ) native=$(effects hoopoe.native) wait=$(q "SELECT json_extract(content,'\$.state') FROM superagent_document_v1 WHERE document_scope='deferred-request'")" >> "$E/native-timeline.txt"
    [ "$(effects hoopoe.native)" = confirmed ] && break; sleep 1
  done
  ct grant-permission --todo fix-page --worker "$W" --decision allow_once > "$E/grant-again.json" 2> "$E/grant-again.err"; echo "exit=$?" >> "$E/grant-again.err"
  sleep 20
  q "SELECT content FROM superagent_document_v1 WHERE document_scope IN ('superagent-effect','deferred-request')" > "$E/superagent-documents.json"
  check "one person decision reaches one native Effect, confirmed, and its Wait is spent" \
    "$(effects hoopoe.native) $(q "SELECT json_extract(content,'\$.state') FROM superagent_document_v1 WHERE document_scope='deferred-request'")" "confirmed consumed"

  done_() { [ "$(git -C "$wt" rev-list --count "$base..HEAD")" -ge 1 ] && [ -z "$(git -C "$wt" status --porcelain)" ] && [ "$(hc get "$W" | field "['status']['state']")" = idle ]; }
  wait_for 120 done_
  candidate=$(git -C "$wt" rev-parse HEAD)
  git -C "$wt" diff --stat "$base" "$candidate" > "$E/diff-stat.txt"
  git -C "$wt" log --format='%H %s' "$base..$candidate" > "$E/candidate-log.txt"
  git -C "$fixture" worktree add -q --detach "$T/verify" "$candidate"
  (cd "$T/verify" && node --test > "$E/tests-after.txt" 2>&1); check "tests pass at the candidate commit" "$?" "0"
  check "the Worker changed only src/page.js" "$(git -C "$wt" diff --name-only "$base" "$candidate")" "src/page.js"
  record > "$E/record-end.json"
  python3 - "$E/record-end.json" "$call" > "$E/approval-continuation.json" <<'EOF'
import json,sys
r=json.load(open(sys.argv[1]));call=sys.argv[2]
tool=[t for t in r["tools"] if t["id"]==call]
after=[t for t in r["tools"] if tool and t["line"]>tool[0]["line"]]
print(json.dumps({"approved_call":tool,"later_tool_calls":len(after)},indent=1))
EOF
  check "the approved call ran in the original session, once, and the session went on" \
    "$(python3 -c 'import json,sys;a=json.load(open(sys.argv[1]));t=a["approved_call"];print(len(t),bool(t and t[0].get("result_line")),a["later_tool_calls"]>0)' "$E/approval-continuation.json")" "1 True True"
  check "every Task marker reached the native session exactly once, and no second send was admitted while unknown" \
    "$(python3 -c 'import json,sys;print(" ".join(str(v) for v in json.load(open(sys.argv[1]))["markers"].values()))' "$E/record-end.json")" \
    "$(q "SELECT count(*) FROM actions WHERE todo_id='fix-page' AND kind='send'" | python3 -c 'import sys;print(" ".join(["1"]*int(sys.stdin.read())))')"
fi

q "SELECT id,kind,state,sender,association,native_session,target,intent,receipt,created,updated FROM actions ORDER BY created" > "$E/ledger.txt"
keep bot-workers-end ct bot-workers --session "$session"
ct stop >/dev/null; wait_for 36 '! pgrep -f "chief_time --root $R driver|host.ts --root $R" >/dev/null'
grep -o '"todo":"[^"]*","event":"[^"]*","outcome":"[^"]*","summary":"[^"]*"' "$T/driver.log" > "$E/chief-runs.txt"
kill "$D" 2>/dev/null; hc kill "$W" >/dev/null 2>&1; sleep 1; hc rm "$W" >/dev/null 2>&1
hashes > "$E/bot-after.sha256"
check "the Bot source is unchanged" "$(diff -q "$E/bot-before.sha256" "$E/bot-after.sha256" >/dev/null && echo same)" "same"
check "no Bot SOUL or MEMORY line appears in the evidence" "$(python3 - "$src" "$E" <<'EOF'
import pathlib,sys
src,ev=pathlib.Path(sys.argv[1]),pathlib.Path(sys.argv[2])
lines={l.strip() for f in src.rglob("*.md") for l in f.read_text(errors="replace").splitlines() if len(l.strip())>=24}
print(sum(1 for f in ev.rglob("*") if f.is_file() for l in lines if l in f.read_text(errors="replace")))
EOF
)" "0"
check "the Worker terminal is removed and the driver has exited" "$(hc ls --all --json | python3 -c 'import json,sys;print(sum(t["address"]==sys.argv[1] for t in json.load(sys.stdin)["terminals"]))' "$W") $(kill -0 "$D" 2>/dev/null && echo alive || echo gone)" "0 gone"
log "summary pass=$pass fail=$fail temp=$T evidence=$E"
[ "$fail" = 0 ]
