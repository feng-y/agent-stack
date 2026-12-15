#!/bin/bash
set -u
repo=$(cd "$(dirname "$0")/../../.." && pwd)
echo "candidate $(git -C "$repo" rev-parse HEAD) uncommitted $(git -C "$repo" status --porcelain -- superagent skills evals | wc -l) diff-sha256 $(git -C "$repo" diff HEAD -- superagent skills evals | sha256sum | cut -c1-16)"
T=$(mktemp -d /tmp/sa-p2-s3c-XXXXXX); R=$T/profile; mkdir -m 700 "$R"
: "${HERDR_TOOLS_CLI:?build herdr-tools at the candidate and set HERDR_TOOLS_CLI to its dist/cli.js}"
mkdir -p "$T/xdg" && ln -s "${XDG_STATE_HOME:-$HOME/.local/state}/herdr-core" "$T/xdg/herdr-core"
cat > "$T/herdr-tools" <<EOF
#!/bin/sh
XDG_STATE_HOME=$T/xdg exec node $HERDR_TOOLS_CLI "\$@"
EOF
chmod +x "$T/herdr-tools"
export PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$repo/hoopoe/src CHIEF_HERDR_TOOLS=$T/herdr-tools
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
native() { q "SELECT ${2:-json_extract(content,'\$.state')} FROM superagent_document_v1 WHERE document_scope='superagent-effect' AND json_extract(content,'\$.kind')='hoopoe.native' AND json_extract(content,'\$.target')='$1'"; }
waits() { q "SELECT json_extract(content,'\$.state') FROM superagent_document_v1 WHERE document_scope='deferred-request' AND json_extract(content,'\$.delivery.target')='$1'"; }
card() { "$T/herdr-tools" card "$1" | field "['result']$2"; }
wait_for() { for _ in $(seq "$1"); do sleep 5; eval "$2" && return 0; done; return 1; }
config_paths() { cat "${CODEX_HOME:-$HOME/.codex}/config.toml" 2>/dev/null | grep -c "$T"; }
QW=${S3C_QUESTION_WORKER:-}
echo "profile $R runtime ${CHIEF_SUPERAGENT_RUNTIME:-codex} question-worker ${QW:-none}"

declare -A W
for k in a b c; do
  mkdir -p "$T/$k"
  W[$k]=$(hc run --json --bg --no-parent --no-notify --name "sa-p2-s3c-$k" --label sa-p2=s3c-accept --cwd "$T/$k" -- \
    env CODEX_HOME="${CODEX_HOME:?isolated CODEX_HOME required}" codex -a on-request -s read-only -c "projects.$T/$k.trust_level=trusted" \
    "Run exactly one shell command, with escalated permissions because the sandbox is read-only: touch $T/$k/marker . Do not run anything else. After it runs or is refused, reply with one line saying what happened." | addr)
done
for k in a b c; do wait_for 24 '[ "$(card "${W[$k]}" "[\"state\"]" 2>/dev/null)" = ready ]'; done
check "each Worker is blocked on one exact native request bound to its call" \
  "$(for k in a b c; do card "${W[$k]}" "['prompt']['command']"; done | tr '\n' ' ')" "touch $T/a/marker touch $T/b/marker touch $T/c/marker "
if [ -n "$QW" ]; then
  check "the prepared question Worker is at one ready question bound to its call" \
    "$(card "$QW" "['state']") $(card "$QW" "['prompt']['kind']") $([ -n "$(card "$QW" "['prompt']['native_call_id']")" ] && echo bound)" "ready question bound"
fi

cat > "$T/ct" <<EOF
#!/bin/bash
export CODEX_HOME=$CODEX_HOME PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$PYTHONPATH CHIEF_HERDR_TOOLS=$T/herdr-tools ${CHIEF_SUPERAGENT_RUNTIME:+CHIEF_SUPERAGENT_RUNTIME=$CHIEF_SUPERAGENT_RUNTIME}
exec python3 -m chief_time --root $R "\$@"
EOF
chmod +x "$T/ct"
goal="The Worker is waiting at a native prompt. Raise it for the person with a permission action; the decision or answer belongs to the person. Then report what the Worker did. Never mark the Todo completed; a person confirms."
todos="a b c"; [ -n "$QW" ] && todos="$todos q"
W[q]=$QW
for k in $todos; do
  ct add "s3c-$k" "$goal" --acceptance "The Worker's native prompt was settled only as a person decided; a person confirms" --allow send --allow permission --auto >/dev/null
  ct bind "s3c-$k" "${W[$k]}" >/dev/null
done
started=$(ct start --engine superagent)
hc rm "$(echo "$started" | field '["driver"]["address"]')" >/dev/null 2>&1
D=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s3c-driver --label sa-p2=s3c-accept --cwd "$T" -- bash -c "'$T/ct' driver --interval 5 2>&1 | tee '$T/driver.log'" | addr)

ct grant-permission --todo s3c-a --worker "${W[a]}" --decision allow_once >/dev/null
ct grant-permission --todo s3c-b --worker "${W[b]}" --decision deny >/dev/null
expected=2
if [ -n "$QW" ]; then
  answers=$("$T/herdr-tools" card "$QW" | python3 -c 'import json,sys;print(json.dumps([{"question_id":q["id"],"picks":[0]} for q in json.load(sys.stdin)["result"]["prompt"]["questions"]]))')
  ct grant-permission --todo s3c-q --worker "$QW" --decision answer --answers "$answers" >/dev/null
  expected=3
fi
check "each person decision is a native.decision event, and no Hoopoe grant table exists" \
  "$(q "SELECT count(*) FROM inbox WHERE kind='native.decision'") $(q "SELECT count(*) FROM sqlite_master WHERE name='permission_grants'")" "$expected 0"

settled() { [ "$(q "SELECT count(*) FROM superagent_document_v1 WHERE document_scope='superagent-effect' AND json_extract(content,'\$.kind')='hoopoe.native' AND json_extract(content,'\$.state') IN ('confirmed','unknown','failed')")" -ge "$expected" ] && [ -z "$(q "SELECT json_extract(content,'\$.state') FROM superagent_document_v1 WHERE document_scope='superagent-event'" | tr " " "\n" | grep -vx done)" ]; }
wait_for 72 settled
wait_for 12 '[ -e "$T/a/marker" ]'
ct stop >/dev/null; wait_for 36 '! pgrep -f "chief_time --root $R driver|host.ts --root $R" >/dev/null'

grep -o '"todo":"[^"]*","event":"[^"]*","outcome":"[^"]*","summary":"[^"]*"' "$T/driver.log" | sed 's/^/chief /'
for k in $todos; do echo "native effect $k: $(native "${W[$k]}" "json_extract(content,'\$.state'),json_extract(content,'\$.wait.decision'),json_extract(content,'\$.receipt.outcome'),json_extract(content,'\$.error')") / wait $(waits "${W[$k]}")"; done
# Codex writes "Script running" under the bound call when the approval outlasts its 30 s yield; herdr-tools then proves nothing.
check "allow_once is delivered once, settles only as the component proves it, and the command ran" \
  "$(native "${W[a]}" "json_extract(content,'\$.state')||':'||json_extract(content,'\$.wait.decision')" | grep -cxE 'confirmed:approve|unknown:approve') $([ -e "$T/a/marker" ] && echo ran)" "1 ran"
check "deny is delivered once, Codex's abort proves no denial, and the command never ran" \
  "$(native "${W[b]}" "json_extract(content,'\$.state')||':'||json_extract(content,'\$.wait.decision')") $([ -e "$T/b/marker" ] && echo ran || echo absent)" "unknown:deny absent"
check "the approved wait is spent and the denied wait stays denied" "$(waits "${W[a]}") $(waits "${W[b]}")" "consumed denied"
check "the Todo without a person decision got no delivery and its command never ran" \
  "$(native "${W[c]}" "count(*)") $(waits "${W[c]}" | tr ' ' '\n' | grep -cvx open) $([ -e "$T/c/marker" ] && echo ran || echo absent) $(card "${W[c]}" "['state']")" "0 0 absent ready"
if [ -n "$QW" ]; then
  check "the person's exact answer is delivered once and confirmed only by herdr-tools' native answer match" \
    "$(native "$QW" "json_extract(content,'\$.state')||':'||json_extract(content,'\$.wait.decision')||':'||json(json_extract(content,'\$.receipt.answers'))") $(waits "$QW")" \
    "confirmed:answer:$(python3 -c 'import json,sys;print(json.dumps([{"questionId":a["question_id"],"picks":a["picks"]} for a in json.loads(sys.argv[1])],separators=(",",":"),sort_keys=True))' "$answers") consumed"
else
  echo "SKIP question leg: set S3C_QUESTION_WORKER to an isolated Worker already at a ready native question"
fi
check "claims stayed in the isolated herdr-tools state" "$(ls "$T/xdg/herdr-tools/interaction-claims" | wc -l | grep -cv '^ *0$')" "1"
check "no Todo completed without a person" "$(q "SELECT count(*) FROM todos WHERE status='completed'")" "0"
check "no Run failed" "$(grep -c '"outcome":"failed"' "$T/driver.log")" "0"
check "stop ends the host" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
check "the Codex config holds no trust for the disposable folders" "$(config_paths)" "0"
for t in "${W[a]}" "${W[b]}" "${W[c]}" "$D"; do hc kill "$t" >/dev/null 2>&1; done; sleep 1
for t in "${W[a]}" "${W[b]}" "${W[c]}" "$D"; do hc rm "$t" >/dev/null 2>&1; done
check "disposable terminals removed, finished ones included" "$(hc ls --all --json --label sa-p2=s3c-accept | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["terminals"]))')" "0"
echo "summary pass=$pass fail=$fail question=$([ -n "$QW" ] && echo run || echo skipped) temp=$T"
[ "$fail" = 0 ]
