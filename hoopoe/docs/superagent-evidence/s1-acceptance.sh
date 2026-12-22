#!/bin/bash
# S1 real acceptance on an isolated Profile: normal entry, single owner, restart dedupe.
set -u
repo=$(cd "$(dirname "$0")/../../.." && pwd)
echo "candidate $(git -C "$repo" rev-parse HEAD) uncommitted $(git -C "$repo" status --porcelain -- superagent skills evals | wc -l) diff-sha256 $(git -C "$repo" diff HEAD -- superagent skills evals | sha256sum | cut -c1-16)"
T=$(mktemp -d /tmp/sa-p2-s1-XXXXXX); R=$T/profile; mkdir -m 700 "$R"
export PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$repo/hoopoe/src
ct() { python3 -m chief_time --root "$R" "$@"; }
pass=0 fail=0
check() { if [ "$2" = "$3" ]; then echo "PASS $1"; pass=$((pass+1)); else echo "FAIL $1: got [$2] want [$3]"; fail=$((fail+1)); fi; }
addr() { python3 -c 'import json,sys;print(json.load(sys.stdin)["address"])'; }
q() { python3 - "$R" "$1" <<'EOF'
import sqlite3,sys
root,sql=sys.argv[1],sys.argv[2]
db=sqlite3.connect(f"file:{root}/{'superagent/superagent.db' if 'superagent_document' in sql else 'chief.db'}?mode=ro",uri=True)
print(" ".join(str(c) for r in db.execute(sql) for c in r))
EOF
}
events="SELECT json_extract(content,'\$.eventId') FROM superagent_document_v1 WHERE document_scope='superagent-event' ORDER BY 1"
host() { pgrep -f "superagent-host/host.ts --root $R"; }
echo "profile $R"

cat > "$T/ct" <<EOF
#!/bin/bash
export PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$PYTHONPATH
exec python3 -m chief_time --root $R "\$@"
EOF
chmod +x "$T/ct"
W=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s1-w --label sa-p2=s1 --cwd "$T" -- bash "$repo/superagent/acceptance/hoopoe/worker.sh" "$T/w.log" | addr)
sleep 2
ct add s1-todo "S1 ingestion check" --acceptance "event reaches SuperAgent" --allow send --auto >/dev/null
ct bind s1-todo "$W" >/dev/null
identity_before=$(q "SELECT worker_id,binding,route_state FROM workers")
authority_before=$(q "SELECT g.authority,g.revision,t.revision FROM todos t JOIN goal_revisions g ON g.todo_id=t.id")

started=$(ct start --engine superagent)
check "start --engine superagent engages the Profile" "$(echo "$started" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["engine"],d["chief"]["mode"])')" "superagent auto"
# start_driver launched through hc, whose environment lacks this checkout's PYTHONPATH; run the same entry with it instead.
hc rm "$(echo "$started" | python3 -c 'import json,sys;print(json.load(sys.stdin)["driver"]["address"])')" >/dev/null 2>&1
D=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s1-driver --label sa-p2=s1 --cwd "$T" -- "$T/ct" driver --interval 5 | addr)
sleep 15
check "add and bind arrive as SuperAgent events" "$(q "$events")" "hoopoe:inbox:adopt:$(q "SELECT id FROM inbox WHERE kind='worker.adopted'" | cut -d: -f2) hoopoe:inbox:todo:s1-todo:1"
check "ingested inbox rows are handed to SuperAgent" "$(q "SELECT DISTINCT disposition FROM inbox")" "superagent"
check "second driver refuses" "$(ct driver --interval 5 2>&1 | tail -1)" '{"error": "driver already running"}'
fenced='{"error": "this Profile is managed by its SuperAgent host; native Chief commands are fenced"}'
check "native tick refuses" "$(ct tick 2>&1 | tail -1)" "$fenced"
check "native Chief claim refuses" "$(ct claim w1 --generation 0 2>&1 | tail -1)" "$fenced"
check "native start refuses" "$(ct start --terminal "$W" 2>&1 | tail -1)" "$fenced"
check "rerun start while the host runs is idempotent" "$(ct start --engine superagent | python3 -c 'import json,sys;print(json.load(sys.stdin)["state"])')" "already_running"

first=$(host); kill -9 "$first"; sleep 1
hc send "$W" "finish [superagent-op:s1-harness]" >/dev/null
sleep 20
second=$(host)
check "killed host is restarted by its driver" "$([ -n "$second" ] && [ "$second" != "$first" ] && echo yes)" "yes"
check "worker done after restart is ingested once, no duplicates" "$(q "$events" | tr ' ' '\n' | sort | uniq -d | wc -l) $(q "$events" | wc -w)" "0 3"

py=$(pgrep -f "chief_time --root $R driver"); hc kill "$D" >/dev/null 2>&1; sleep 3
check "driver and host end with their hc terminal" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
setsid "$T/ct" driver --interval 5 >"$T/driver2.out" 2>&1 </dev/null &
sleep 8; kill -9 "$(pgrep -f "chief_time --root $R driver")"; sleep 2
check "orphaned host keeps driver.lock" "$([ -n "$(host)" ] && echo alive) $(ct driver --interval 5 2>&1 | tail -1)" 'alive {"error": "driver already running"}'
ct stop >/dev/null; sleep 14
check "stop ends the host" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
check "Worker identity unchanged" "$(q "SELECT worker_id,binding,route_state FROM workers")" "$identity_before"
check "Todo authority unchanged" "$(q "SELECT g.authority,g.revision,t.revision FROM todos t JOIN goal_revisions g ON g.todo_id=t.id")" "$authority_before"

hc kill "$W" >/dev/null 2>&1; sleep 1; hc rm "$W" >/dev/null 2>&1; hc rm "$D" >/dev/null 2>&1
check "disposable terminals removed" "$(hc ls --json --label sa-p2=s1 | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["terminals"]))')" "0"
echo "summary pass=$pass fail=$fail temp=$T"
[ "$fail" = 0 ]
