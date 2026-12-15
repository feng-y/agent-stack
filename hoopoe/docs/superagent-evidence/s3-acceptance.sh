#!/bin/bash
set -u
repo=$(cd "$(dirname "$0")/../../.." && pwd)
echo "candidate $(git -C "$repo" rev-parse HEAD) uncommitted $(git -C "$repo" status --porcelain -- superagent skills evals | wc -l) diff-sha256 $(git -C "$repo" diff HEAD -- superagent skills evals | sha256sum | cut -c1-16)"
T=$(mktemp -d /tmp/sa-p2-s3-XXXXXX); R=$T/profile; mkdir -m 700 "$R" "$T/bin"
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
doc() { q "SELECT $1 FROM superagent_document_v1 WHERE document_scope='$2' AND json_extract(content,'\$.scope.workRef')='$3' ${4:-} ORDER BY json_extract(content,'\$.createdAt')"; }
sends() { doc "json_extract(content,'\$.state')" superagent-effect "$1" "AND json_extract(content,'\$.kind')='hoopoe.send'"; }
events() { doc "json_extract(content,'\$.state')" superagent-event "$1" "AND json_extract(content,'\$.eventId') LIKE '$2'"; }
host() { pgrep -f "superagent-host/host.ts --root $R"; }
wait_for() { for _ in $(seq "$1"); do sleep 5; eval "$2" && return 0; done; return 1; }
echo "profile $R runtime ${CHIEF_SUPERAGENT_RUNTIME:-codex}"

real=$(command -v hc)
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
export PATH=$T/bin:\$PATH PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$PYTHONPATH ${CHIEF_SUPERAGENT_RUNTIME:+CHIEF_SUPERAGENT_RUNTIME=$CHIEF_SUPERAGENT_RUNTIME}
exec python3 -m chief_time --root $R "\$@"
EOF
chmod +x "$T/ct"
worker() { hc run --json --bg --no-parent --no-notify --name "sa-p2-s3-$1" --label sa-p2=s3 --cwd "$T" -- bash "$repo/superagent/acceptance/hoopoe/worker.sh" "$T/$1.log" | addr; }
WA=$(worker a); WB=$(worker b); sleep 2
echo "$WA" > "$T/inject"
for todo in s3-a s3-b; do
  ct add "$todo" "Get the Worker to finish its fixture steps. It finishes only when an instruction contains the word finish." \
    --acceptance "The Worker reports all steps done and a person confirms the fixture output" --allow send --auto >/dev/null
done
ct bind s3-a "$WA" >/dev/null; ct bind s3-b "$WB" >/dev/null
started=$(ct start --engine superagent)
hc rm "$(echo "$started" | python3 -c 'import json,sys;print(json.load(sys.stdin)["driver"]["address"])')" >/dev/null 2>&1
D=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s3-driver --label sa-p2=s3 --cwd "$T" -- bash -c "'$T/ct' driver --interval 5 2>&1 | tee '$T/driver.log'" | addr)

wait_for 60 '[ "$(sends s3-a)" = unknown ]'
check "the lost receipt leaves the delivered send unknown" "$(sends s3-a) $(q "SELECT state FROM actions WHERE todo_id='s3-a' AND kind='send'") $(grep -c '\[chief-msg:' "$T/a.log")" "unknown unknown 1"
first=$(host); kill -9 "$first"
wait_for 12 '[ -n "$(host)" ]'
check "the killed host is restarted by its driver" "$([ -n "$(host)" ] && [ "$(host)" != "$first" ] && echo yes)" "yes"
wait_for 60 '[ -n "$(events s3-b "hoopoe:inbox:hc:%")" ] && [ -z "$(events s3-b "%" | tr " " "\n" | grep -vx done)" ]'
check "the other Todo keeps working: its sends confirm and its worker.done Run completes" \
  "$(sends s3-b | tr ' ' '\n' | sort -u) $(events s3-b 'hoopoe:inbox:hc:%' | tr ' ' '\n' | sort -u)" "confirmed done"
check "after restart and $(events s3-a 'timer:%' | wc -w) follow-up Runs the unknown send is still unknown and not resent" \
  "$(sends s3-a | tr ' ' '\n' | sort -u) $(grep -c '\[chief-msg:' "$T/a.log")" "unknown 1"
check "the unknown send blocks completion of its Todo" "$(q "SELECT status FROM todos WHERE id='s3-a'" | grep -cx completed)" "0"

aid=$(q "SELECT id FROM actions WHERE todo_id='s3-a' AND state='unknown'")
ct reconcile-action "$aid" confirmed "worker log line: $(grep '\[chief-msg:' "$T/a.log" | head -1 | cut -f1) received the marked input" >/dev/null
wait_for 24 '[ "$(events s3-a "effect:%:send:1:confirmed")" = done ]'
check "a person's reconcile confirms the Effect and its receipt continues the Chief" \
  "$(sends s3-a | tr ' ' '\n' | head -1) $(events s3-a 'effect:%:send:1:confirmed')" "confirmed done"
ct stop >/dev/null; sleep 12

for todo in a b; do echo "worker $todo:"; cut -f2 "$T/$todo.log" | grep -v '^$' | sed 's/^/  /'; done
grep -o '"todo":"[^"]*","event":"[^"]*","outcome":"[^"]*","summary":"[^"]*"' "$T/driver.log" | sed 's/^/chief /'
check "every action on both Todos is settled or was resolved by evidence" "$(q "SELECT count(*) FROM actions WHERE state IN ('prepared','unknown')")" "0"
check "no Todo completed without a person" "$(q "SELECT count(*) FROM todos WHERE status='completed'")" "0"
check "no Run failed" "$(grep -c '"outcome":"failed"' "$T/driver.log")" "0"
check "stop ends the host" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
for w in "$WA" "$WB"; do hc kill "$w" >/dev/null 2>&1; done; sleep 1
for w in "$WA" "$WB" "$D"; do hc rm "$w" >/dev/null 2>&1; done
check "disposable terminals removed" "$(hc ls --json --label sa-p2=s3 | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["terminals"]))')" "0"
echo "summary pass=$pass fail=$fail temp=$T"
[ "$fail" = 0 ]
