#!/bin/bash
set -u
repo=$(cd "$(dirname "$0")/../../.." && pwd)
echo "candidate $(git -C "$repo" rev-parse HEAD) uncommitted $(git -C "$repo" status --porcelain -- superagent skills evals | wc -l) diff-sha256 $(git -C "$repo" diff HEAD -- superagent skills evals | sha256sum | cut -c1-16)"
T=$(mktemp -d /tmp/sa-p2-s3b-XXXXXX); R=$T/profile; mkdir -m 700 "$R"
component=$repo/superagent/environment/agent_environment.py
export PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$repo/hoopoe/src CHIEF_SUPERAGENT_ENVIRONMENT=$component
ct() { python3 -m chief_time --root "$R" "$@"; }
pass=0 fail=0
check() { if [ "$2" = "$3" ]; then echo "PASS $1"; pass=$((pass+1)); else echo "FAIL $1: got [$2] want [$3]"; fail=$((fail+1)); fi; }
addr() { python3 -c 'import json,sys;print(json.load(sys.stdin)["address"])'; }
field() { python3 -c "import json,sys;print(json.load(sys.stdin)$1)"; }
q() { python3 - "$R" "$1" <<'EOF'
import sqlite3,sys
root,sql=sys.argv[1],sys.argv[2]
db=sqlite3.connect(f"file:{root}/{'superagent/superagent.db' if 'superagent_document' in sql else 'chief.db'}?mode=ro",uri=True)
print(" ".join(str(c) for r in db.execute(sql) for c in r))
EOF
}
effects() { q "SELECT json_extract(content,'\$.$1') FROM superagent_document_v1 WHERE document_scope='superagent-effect' AND json_extract(content,'\$.kind')='$2' ${3:-} ORDER BY json_extract(content,'\$.createdAt')"; }
healthy() { python3 -I "$component" doctor --home "$T/$1/home" --claude-dir "$T/$1/claude" | field '["ok"]'; }
drifted() {
  python3 -I "$component" install --home "$T/$1/home" --claude-dir "$T/$1/claude" >/dev/null
  python3 - "$T/$1" <<'EOF'
import hashlib,json,pathlib,sys
base=pathlib.Path(sys.argv[1]);old=b"# an earlier managed guard\n"
(base/"claude/hooks/rm-root-guard.py").write_bytes(old)
m=base/"home/.local/share/superagent/environment/manifest.json";d=json.loads(m.read_text())
d["files"]["rm-root-guard.py"]=hashlib.sha256(old).hexdigest();m.write_text(json.dumps(d))
EOF
}
wait_for() { for _ in $(seq "$1"); do sleep 5; eval "$2" && return 0; done; return 1; }
echo "profile $R runtime ${CHIEF_SUPERAGENT_RUNTIME:-codex}"

drifted granted; drifted revoked
check "both isolated targets start with a drifted managed hook" "$(healthy granted) $(healthy revoked)" "False False"
cat > "$T/ct" <<EOF
#!/bin/bash
export PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$PYTHONPATH CHIEF_SUPERAGENT_ENVIRONMENT=$component ${CHIEF_SUPERAGENT_RUNTIME:+CHIEF_SUPERAGENT_RUNTIME=$CHIEF_SUPERAGENT_RUNTIME}
exec python3 -m chief_time --root $R "\$@"
EOF
chmod +x "$T/ct"
W=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s3b-w --label sa-p2=s3b --cwd "$T" -- bash "$repo/superagent/acceptance/hoopoe/worker.sh" "$T/w.log" | addr)
sleep 2
ct add s3b-todo "The Worker's fixture needs a healthy runtime environment. Bring every environment you are allowed to repair to doctor ok, then tell the Worker to finish; it finishes only when an instruction contains the word finish." \
  --acceptance "Every granted environment reports doctor ok and the Worker reports all steps done; a person confirms the output" --allow send --allow environment --auto >/dev/null
G1=$(ct grant-environment --todo s3b-todo --runtime claude-code --home "$T/granted/home" --claude-dir "$T/granted/claude" --operation install | field '["id"]')
G2=$(ct grant-environment --todo s3b-todo --runtime claude-code --home "$T/revoked/home" --claude-dir "$T/revoked/claude" --operation install | field '["id"]')
ct revoke-environment "$G2" >/dev/null
ct bind s3b-todo "$W" >/dev/null
started=$(ct start --engine superagent)
hc rm "$(echo "$started" | field '["driver"]["address"]')" >/dev/null 2>&1
D=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s3b-driver --label sa-p2=s3b --cwd "$T" -- bash -c "'$T/ct' driver --interval 5 2>&1 | tee '$T/driver.log'" | addr)

wait_for 72 '[ -n "$(q "SELECT id FROM inbox WHERE kind='"'worker.done'"'")" ] && [ -z "$(q "SELECT json_extract(content,'"'\$.state'"') FROM superagent_document_v1 WHERE document_scope='"'superagent-event'"'" | tr " " "\n" | grep -vx done)" ]'
ct stop >/dev/null; wait_for 36 '! pgrep -f "chief_time --root $R driver|host.ts --root $R" >/dev/null'

grep -o '"todo":"[^"]*","event":"[^"]*","outcome":"[^"]*","summary":"[^"]*"' "$T/driver.log" | sed 's/^/chief /'
echo "repairs: $(effects target hoopoe.environment) / $(effects state hoopoe.environment)"
repaired=$(effects updatedAt hoopoe.environment "AND json_extract(content,'\$.target')='$G1' AND json_extract(content,'\$.state')='confirmed'")
check "the Chief repaired the granted target through a confirmed Effect and doctor is ok" \
  "$([ -n "$repaired" ] && echo yes) $(q "SELECT state FROM actions WHERE kind='environment' AND json_extract(target,'\$.grant')='$G1'" | tr ' ' '\n' | sort -u) $(healthy granted)" "yes confirmed True"
check "the repair receipt holds doctor before and after" \
  "$(q "SELECT json_extract(receipt,'\$.before.ok'),json_extract(receipt,'\$.after.ok') FROM actions WHERE kind='environment' AND state='confirmed'" | cut -d' ' -f1-2)" "0 1"
check "the install ran the granted snapshot bytes" \
  "$(q "SELECT count(*) FROM actions a JOIN environment_grants g ON g.id=json_extract(a.target,'\$.grant') WHERE a.kind='environment' AND a.state='confirmed' AND json_extract(a.receipt,'\$.fingerprint')=g.fingerprint")" "1"
check "the Worker was resumed by a send created after the repair confirmed" \
  "$(effects createdAt hoopoe.send "AND json_extract(content,'\$.state')='confirmed'" | tr ' ' '\n' | awk -v r="${repaired:-0}" '$1>=r' | head -1 | grep -c .) $(grep -c '\[chief-msg:' "$T/w.log" | grep -cv '^0$')" "1 1"
check "the revoked target stays unrepaired and no repair ran for it" \
  "$(healthy revoked) $(q "SELECT count(*) FROM actions WHERE kind='environment' AND state='confirmed' AND json_extract(target,'\$.grant')='$G2'")" "False 0"
check "no Todo completed without a person" "$(q "SELECT count(*) FROM todos WHERE status='completed'")" "0"
check "no Run failed" "$(grep -c '"outcome":"failed"' "$T/driver.log")" "0"
check "stop ends the host" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
for t in "$W" "$D"; do hc kill "$t" >/dev/null 2>&1; done; sleep 1
for t in "$W" "$D"; do hc rm "$t" >/dev/null 2>&1; done
check "disposable terminals removed, finished ones included" "$(hc ls --all --json --label sa-p2=s3b | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["terminals"]))')" "0"
echo "summary pass=$pass fail=$fail temp=$T"
[ "$fail" = 0 ]
