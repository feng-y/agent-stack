#!/bin/bash
set -u
repo=$(cd "$(dirname "$0")/../../.." && pwd)
echo "candidate $(git -C "$repo" rev-parse HEAD) uncommitted $(git -C "$repo" status --porcelain -- superagent skills evals | wc -l) diff-sha256 $(git -C "$repo" diff HEAD -- superagent skills evals | sha256sum | cut -c1-16)"
echo "script $(sha256sum "$0" | cut -c1-16)"
: "${CODEX_HOME:?isolated CODEX_HOME required}"
T=$(mktemp -d /tmp/sa-p2-s5-XXXXXX); R=$T/profile; mkdir -m 700 "$R" "$T/bin" "$T/w"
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
hcstate() { hc get "$1" | python3 -c 'import json,sys;print((json.load(sys.stdin).get("status") or {}).get("state"))'; }
wait_for() { for _ in $(seq "$1"); do sleep 5; eval "$2" && return 0; done; return 1; }
marks() { python3 - "$@" <<'EOF'
import json,sys,pathlib,os
cwd,aid,tag=sys.argv[1],sys.argv[2],(sys.argv[3:] or ["chief-msg"])[0]
home=pathlib.Path(os.environ.get("CODEX_HOME",pathlib.Path.home()/".codex"))/"sessions"
n=0
for f in home.rglob("*.jsonl"):
    with f.open() as h:
        first=json.loads(h.readline() or "{}")
        if ((first.get("payload") or {}).get("cwd"))!=cwd: continue
        for l in h:
            if not l.strip(): continue
            r=json.loads(l); p=r.get("payload") or {}
            if r.get("type")=="response_item" and p.get("type")=="message" and p.get("role")=="user":
                n+=json.dumps(p.get("content")).count("["+tag+":"+aid+"]")
print(n)
EOF
}
eff() { q "SELECT IFNULL(json_extract(content,'\$.state'),'')||'|'||IFNULL(json_extract(content,'\$.attempts'),'')||'|'||IFNULL(json_extract(content,'\$.settledBy'),'')||'|'||IFNULL(json_extract(content,'\$.personEvidence'),'') FROM superagent_document_v1 WHERE document_scope='superagent-effect' AND json_extract(content,'\$.operationId')='$1'"; }
effstate() { eff "$1" | cut -d'|' -f1; }
action_state() { q "SELECT state FROM actions WHERE id='$1'"; }
say() { ct say "@$W" "$1" | python3 -c 'import json,sys;print(json.load(sys.stdin)["action"])'; }

real=$(command -v hc)
cat > "$T/bin/hc" <<EOF
#!/bin/bash
last="\${@: -1}"
if [ "\$1" = send ] && printf '%s\n' "\$last" | grep -q "s5-lost-receipt-probe"; then
  "$real" "\$@" > "$T/lost.receipt" 2>&1
  echo "connection lost"
  exit 0
fi
if [ "\$1" = send ] && printf '%s\n' "\$last" | grep -q "s5-unseen-receipt-probe"; then
  set -- "\${@:1:\$((\$#-1))}" "\${last//\\[chief-msg:/[probe-msg:}"
  "$real" "\$@" > "$T/unseen.receipt" 2>&1
  echo "connection lost"
  exit 0
fi
if [ "\$1" = send ] && printf '%s\n' "\$last" | grep -q "s5-absent-receipt-probe"; then
  echo "connection lost"
  exit 0
fi
exec "$real" "\$@"
EOF
chmod +x "$T/bin/hc"
cat > "$T/ct" <<EOF
#!/bin/bash
export CODEX_HOME=$CODEX_HOME PATH=$T/bin:\$PATH PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$PYTHONPATH
exec python3 -m chief_time --root $R "\$@"
EOF
chmod +x "$T/ct"

W=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s5-w --label sa-p2=s5-accept --cwd "$T/w" -- \
  env CODEX_HOME="${CODEX_HOME:?isolated CODEX_HOME required}" codex -a never -s danger-full-access -c "projects.$T/w.trust_level=trusted" | addr)
wait_for 36 '[ "$(hcstate "$W" 2>/dev/null)" = idle ]'
check "the real Codex Worker starts idle in its own repository" "$(hcstate "$W")" "idle"

ct add s5-msg "Wait for a person's message. Never complete the Todo; a person confirms." --acceptance "A person's message reaches the Worker once, and an unknown send is settled only by a person with evidence" --allow send --auto >/dev/null
ct bind s5-msg "$W" >/dev/null
started=$(ct start --engine superagent)
hc rm "$(echo "$started" | python3 -c 'import json,sys;print(json.load(sys.stdin)["driver"]["address"])')" >/dev/null 2>&1
ct mode manual >/dev/null
check "the SuperAgent Profile starts in manual with the Todo live" "$(q "SELECT mode FROM chief WHERE slot=1") $(q "SELECT status FROM todos WHERE id='s5-msg'")" "manual pending"
D=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s5-driver --label sa-p2=s5-accept --cwd "$T" -- bash -c "'$T/ct' driver --interval 5 2>&1 | tee '$T/driver.log'" | addr)
wait_for 24 'pgrep -f "host.ts --root $R" >/dev/null'

# B1: a person's message is delivered through its Effect while the Profile is manual.
runs0=$(q "SELECT count(*) FROM superagent_document_v1 WHERE document_scope='superagent-run'")
aid1=$(say "s5-manual-delivery-probe")
check "ct say puts the Todo in manual under the manual Profile" "$(q "SELECT mode FROM todos WHERE id='s5-msg'") $(q "SELECT mode FROM chief WHERE slot=1") $(q "SELECT sender||':'||kind FROM actions WHERE id='$aid1'")" "manual manual human:send"
wait_for 24 '[ "$(action_state "$aid1")" = confirmed ] && [ "$(effstate "hoopoe:human:$aid1")" = confirmed ]'
wait_for 12 '[ "$(marks "$T/w" "$aid1")" = 1 ]'
check "manual Profile delivers the person message once through its hoopoe.human Effect" "$(action_state "$aid1") $(eff "hoopoe:human:$aid1") $(marks "$T/w" "$aid1")" "confirmed confirmed|1|execute| 1"
check "the manual Todo ran no Chief Run after the message" "$(q "SELECT count(*) FROM superagent_document_v1 WHERE document_scope='superagent-run'")" "$runs0"
check "no human send is pending, unknown or cancelled" "$(q "SELECT count(*) FROM actions WHERE state IN ('prepared','unknown')") $(q "SELECT count(*) FROM inbox WHERE kind='human.send_cancelled'")" "0 0"
ct mode auto >/dev/null
check "manual -> auto resumes the same SuperAgent Profile" "$(q "SELECT mode FROM chief WHERE slot=1")" "auto"

# B2: stopped holds a queued person message without cancelling it; resume delivers it once.
ct stop >/dev/null
wait_for 36 '! pgrep -f "chief_time --root $R driver|host.ts --root $R" >/dev/null'
check "stop ends the host and driver" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
aid2=$(say "s5-stopped-probe")
check "a person message queued while stopped stays prepared and records no Effect" "$(q "SELECT mode FROM chief WHERE slot=1") $(action_state "$aid2") $(q "SELECT count(*) FROM superagent_document_v1 WHERE document_scope='superagent-effect' AND json_extract(content,'\$.operationId')='hoopoe:human:$aid2'")" "stopped prepared 0"
sleep 12
check "while stopped the message is not delivered and not cancelled" "$(action_state "$aid2") $(marks "$T/w" "$aid2") $(q "SELECT count(*) FROM inbox WHERE kind='human.send_cancelled'")" "prepared 0 0"
ct mode auto >/dev/null
D2=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s5-driver2 --label sa-p2=s5-accept --cwd "$T" -- bash -c "'$T/ct' driver --interval 5 2>&1 | tee -a '$T/driver.log'" | addr)
wait_for 24 'pgrep -f "host.ts --root $R" >/dev/null'
wait_for 24 '[ "$(action_state "$aid2")" = confirmed ] && [ "$(effstate "hoopoe:human:$aid2")" = confirmed ]'
wait_for 12 '[ "$(marks "$T/w" "$aid2")" = 1 ]'
check "after resume the held message is delivered once through its Effect" "$(action_state "$aid2") $(eff "hoopoe:human:$aid2") $(marks "$T/w" "$aid2")" "confirmed confirmed|1|execute| 1"

# B3: a person settles an unknown Effect with evidence, confirmed and absent.
ct mode manual >/dev/null
check "the Profile returns to manual for unknown settlement" "$(q "SELECT mode FROM chief WHERE slot=1")" "manual"
aid3=$(say "s5-lost-receipt-probe")
wait_for 12 '[ "$(marks "$T/w" "$aid3")" = 1 ]'
wait_for 36 '[ "$(action_state "$aid3")" = confirmed ] && [ "$(effstate "hoopoe:human:$aid3")" = confirmed ]'
check "in manual, a lost receipt the Worker answered settles its Effect by status, sent once" "$(action_state "$aid3") $(eff "hoopoe:human:$aid3") $(marks "$T/w" "$aid3") $(grep -c '"started"' "$T/lost.receipt")" "confirmed confirmed|1|status| 1 1"

aid5=$(say "s5-unseen-receipt-probe")
wait_for 24 '[ "$(action_state "$aid5")" = unknown ] && [ "$(effstate "hoopoe:human:$aid5")" = unknown ]'
wait_for 12 '[ "$(marks "$T/w" "$aid5" probe-msg)" = 1 ]'
check "a send Hoopoe cannot see reached the Worker and leaves the action and Effect unknown" "$(action_state "$aid5") $(effstate "hoopoe:human:$aid5") $(marks "$T/w" "$aid5" probe-msg) $(marks "$T/w" "$aid5")" "unknown unknown 1 0"
sleep 22
check "the unknown person send is never resent" "$(action_state "$aid5") $(effstate "hoopoe:human:$aid5") $(marks "$T/w" "$aid5" probe-msg) $(marks "$T/w" "$aid5")" "unknown unknown 1 0"
evidence5="Worker transcript holds exactly one [probe-msg:$aid5]"
ct resolve-effect --todo s5-msg --operation "hoopoe:human:$aid5" --outcome confirmed --evidence "$evidence5" >/dev/null
wait_for 24 '[ "$(action_state "$aid5")" = confirmed ] && [ "$(effstate "hoopoe:human:$aid5")" = confirmed ]'
check "a person's confirmed evidence settles the unknown Effect and its action" "$(eff "hoopoe:human:$aid5") $(action_state "$aid5")" "confirmed|1|person|$evidence5 confirmed"
check "the confirmed settlement receipt carries the person's evidence and the control row was acknowledged" "$(q "SELECT count(*) FROM superagent_document_v1 WHERE document_scope='superagent-event' AND json_extract(content,'\$.payload.operationId')='hoopoe:human:$aid5' AND json_extract(content,'\$.payload.settledBy')='person' AND json_extract(content,'\$.payload.personEvidence')='$evidence5'") $(q "SELECT settled FROM inbox WHERE kind='effect.resolve' AND json_extract(payload,'\$.operationId')='hoopoe:human:$aid5'")" "1 1"

aid4=$(say "s5-absent-receipt-probe")
wait_for 24 '[ "$(action_state "$aid4")" = unknown ] && [ "$(effstate "hoopoe:human:$aid4")" = unknown ]'
sleep 12
check "a send that never reached the Worker stays unknown with no transcript marker" "$(action_state "$aid4") $(effstate "hoopoe:human:$aid4") $(marks "$T/w" "$aid4")" "unknown unknown 0"
evidence4="Worker transcript has no [chief-msg:$aid4]"
ct resolve-effect --todo s5-msg --operation "hoopoe:human:$aid4" --outcome absent --evidence "$evidence4" >/dev/null
wait_for 24 '[ "$(action_state "$aid4")" = absent ] && [ "$(effstate "hoopoe:human:$aid4")" = failed ]'
check "a person's absent evidence settles the unknown Effect failed and its action absent" "$(eff "hoopoe:human:$aid4") $(action_state "$aid4") $(marks "$T/w" "$aid4")" "failed|1|person|$evidence4 absent 0"
sleep 12
check "the absent settlement is final and the send is never resent" "$(effstate "hoopoe:human:$aid4") $(marks "$T/w" "$aid4") $(action_state "$aid4")" "failed 0 absent"
check "the absent control row was acknowledged" "$(q "SELECT settled FROM inbox WHERE kind='effect.resolve' AND json_extract(payload,'\$.operationId')='hoopoe:human:$aid4'")" "1"

ct stop >/dev/null; wait_for 36 '! pgrep -f "chief_time --root $R driver|host.ts --root $R" >/dev/null'
check "stop ends the host" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
check "no Todo completed without a person" "$(q "SELECT count(*) FROM todos WHERE status='completed'")" "0"
check "no Run failed" "$(grep -c '"outcome":"failed"' "$T/driver.log")" "0"
check "the Codex config holds no trust for the disposable folders" "$(cat "${CODEX_HOME:-$HOME/.codex}/config.toml" 2>/dev/null | grep -c "$T")" "0"
for t in "$W" "$D" "$D2"; do hc kill "$t" >/dev/null 2>&1; done; sleep 1
for t in "$W" "$D" "$D2"; do hc rm "$t" >/dev/null 2>&1; done
check "disposable terminals removed, finished ones included" "$(hc ls --all --json --label sa-p2=s5-accept | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["terminals"]))')" "0"
echo "summary pass=$pass fail=$fail temp=$T"
[ "$fail" = 0 ]
