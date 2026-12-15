#!/bin/bash
set -u
repo=$(cd "$(dirname "$0")/../../.." && pwd)
echo "candidate $(git -C "$repo" rev-parse HEAD) uncommitted $(git -C "$repo" status --porcelain -- superagent skills evals | wc -l) diff-sha256 $(git -C "$repo" diff HEAD -- superagent skills evals | sha256sum | cut -c1-16)"
T=$(mktemp -d /tmp/sa-p2-s2-XXXXXX); R=$T/profile; mkdir -m 700 "$R"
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
doc() { echo "SELECT $1 FROM superagent_document_v1 WHERE document_scope='$2' ${3:-} ORDER BY 1"; }
state() { q "$(doc "json_extract(content,'\$.state')" superagent-event "AND json_extract(content,'\$.eventId') LIKE '$1'")"; }
echo "profile $R runtime ${CHIEF_SUPERAGENT_RUNTIME:-codex}"

cat > "$T/ct" <<EOF
#!/bin/bash
export PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$PYTHONPATH ${CHIEF_SUPERAGENT_RUNTIME:+CHIEF_SUPERAGENT_RUNTIME=$CHIEF_SUPERAGENT_RUNTIME}
exec python3 -m chief_time --root $R "\$@"
EOF
chmod +x "$T/ct"
W=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s2-w --label sa-p2=s2 --cwd "$T" -- bash "$repo/superagent/acceptance/hoopoe/worker.sh" "$T/w.log" | addr)
sleep 2
ct add s2-todo "Get the Worker to finish its fixture steps. It finishes only when an instruction contains the word finish." \
  --acceptance "The Worker reports all steps done and a person confirms the fixture output" --allow send --auto >/dev/null
ct bind s2-todo "$W" >/dev/null
started=$(ct start --engine superagent)
hc rm "$(echo "$started" | python3 -c 'import json,sys;print(json.load(sys.stdin)["driver"]["address"])')" >/dev/null 2>&1
D=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s2-driver --label sa-p2=s2 --cwd "$T" -- bash -c "'$T/ct' driver --interval 5 2>&1 | tee '$T/driver.log'" | addr)

for _ in $(seq 60); do
  sleep 10
  [ -n "$(state 'hoopoe:inbox:%worker.done%')$(q "SELECT id FROM inbox WHERE kind='worker.done'")" ] || continue
  [ -n "$(state 'timer:%')" ] && [ -z "$(state '%' | tr ' ' '\n' | grep -vx done)" ] && break
done
ct stop >/dev/null; sleep 12

sends=$(q "$(doc "json_extract(content,'\$.operationId')||'='||json_extract(content,'\$.state')" superagent-effect "AND json_extract(content,'\$.kind')='hoopoe.send'")")
echo "sends: $sends"
grep -o '"summary":"[^"]*"' "$T/driver.log" | sed 's/^/chief /'
check "the Chief decided a send from the Todo facts and it was delivered with its operation marker" \
  "$(echo "$sends" | tr ' ' '\n' | grep -c '=confirmed') $(grep -c '\[chief-msg:' "$T/w.log")" "$(echo "$sends" | wc -w) $(echo "$sends" | wc -w)"
check "every send receipt event started a Run that completed" "$(state 'effect:hoopoe:s2-todo:%:send:%:confirmed' | tr ' ' '\n' | sort -u)" "done"
check "worker.done reached the Chief as an event and its Run completed" "$(state 'hoopoe:inbox:%' | tr ' ' '\n' | sort -u)" "done"
check "a Chief followup timer fired a Run with no inbound message" "$(state 'timer:chief:%' | tr ' ' '\n' | sort -u)" "done"
check "no send is unknown or repeated" "$(echo "$sends" | tr ' ' '\n' | grep -vc '=confirmed')" "0"
check "worker done is not taken as acceptance" "$(q "SELECT status FROM todos WHERE id='s2-todo'")" "$(q "SELECT status FROM todos WHERE id='s2-todo'" | grep -vx completed)"
check "no Run failed" "$(grep -c '"outcome":"failed"' "$T/driver.log")" "0"
check "stop ends the host" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"

hc kill "$W" >/dev/null 2>&1; sleep 1; hc rm "$W" >/dev/null 2>&1; hc rm "$D" >/dev/null 2>&1
check "disposable terminals removed" "$(hc ls --json --label sa-p2=s2 | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["terminals"]))')" "0"
echo "summary pass=$pass fail=$fail temp=$T"
[ "$fail" = 0 ]
