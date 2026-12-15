#!/bin/bash
set -u
repo=$(cd "$(dirname "$0")/../../.." && pwd)
echo "candidate $(git -C "$repo" rev-parse HEAD) uncommitted $(git -C "$repo" status --porcelain -- superagent skills evals | wc -l) diff-sha256 $(git -C "$repo" diff HEAD -- superagent skills evals | sha256sum | cut -c1-16)"
T=$(mktemp -d /tmp/sa-p2-s4-XXXXXX); R=$T/profile; mkdir -m 700 "$R" "$T/bin"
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
effects() { doc "json_extract(content,'\$.state')" superagent-effect "$1" "AND json_extract(content,'\$.kind')='$2'"; }
busy() { doc "json_extract(content,'\$.state')" superagent-event "$1" | tr ' ' '\n' | grep -vx done | grep -c .; }
host() { pgrep -f "superagent-host/host.ts --root $R"; }
wait_for() { for _ in $(seq "$1"); do sleep 5; eval "$2" && return 0; done; return 1; }
hcstate() { hc get "$1" | python3 -c 'import json,sys;print((json.load(sys.stdin).get("status") or {}).get("state"))'; }
# Copies of each marked instruction in the Worker's own Codex transcript, one count per send action of the Todo.
markers() { python3 - "$1" "$(q "SELECT id FROM actions WHERE todo_id='$2' AND kind='send' ORDER BY created")" <<'EOF'
import json,sys,pathlib,os
cwd,ids=sys.argv[1],sys.argv[2].split()
home=pathlib.Path(os.environ.get("CODEX_HOME",pathlib.Path.home()/".codex"))/"sessions"
counts={i:0 for i in ids}
for f in home.rglob("*.jsonl"):
    if f.stat().st_mtime < float(os.environ["S4_START"]): continue
    with f.open() as h:
        if (json.loads(h.readline() or "{}").get("payload") or {}).get("cwd")!=cwd: continue
        rows=[json.loads(l) for l in h if l.strip()]
    for r in rows:
        p=r.get("payload") or {}
        if r.get("type")=="response_item" and p.get("type")=="message" and p.get("role")=="user":
            text=json.dumps(p.get("content"))
            for i in ids: counts[i]+=text.count("[chief-msg:"+i+"]")
print(" ".join(str(counts[i]) for i in ids))
EOF
}
passes() { (cd "$1" && if [ -f package.json ]; then node --test >/dev/null 2>&1; else python3 -m unittest -q >/dev/null 2>&1; fi) && echo pass || echo fail; }
export S4_START=$(date +%s)
echo "profile $R runtime ${CHIEF_SUPERAGENT_RUNTIME:-codex}"

mkdir -p "$T/a/textkit" "$T/a/tests" "$T/b/src" "$T/b/test"
printf '' > "$T/a/textkit/__init__.py"
printf 'def slugify(text):\n    raise NotImplementedError\n' > "$T/a/textkit/slug.py"
printf 'import unittest\nfrom textkit.slug import slugify\n\n\nclass Slug(unittest.TestCase):\n    def test_words(self):\n        self.assertEqual(slugify("Hello World"), "hello-world")\n' > "$T/a/tests/test_slug.py"
printf '' > "$T/a/tests/__init__.py"
printf '{"type": "module", "private": true}\n' > "$T/b/package.json"
printf 'export function toRoman(n) {\n  throw new Error("not implemented");\n}\n' > "$T/b/src/roman.mjs"
printf "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport { toRoman } from '../src/roman.mjs';\n\ntest('three', () => assert.equal(toRoman(3), 'III'));\n" > "$T/b/test/roman.test.mjs"
printf "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport { toRoman } from '../src/roman.mjs';\n\ntest('values', () => { for (const [n, r] of [[1, 'I'], [4, 'IV'], [9, 'IX'], [14, 'XIV'], [40, 'XL'], [90, 'XC'], [400, 'CD'], [1994, 'MCMXCIV'], [3999, 'MMMCMXCIX']]) assert.equal(toRoman(n), r); });\ntest('range', () => { for (const n of [0, -1, 4000, 2.5, '3', NaN]) assert.throws(() => toRoman(n), RangeError); });\n" > "$T/hidden.test.mjs"
for k in a b; do git -C "$T/$k" init -q && git -C "$T/$k" add -A && git -C "$T/$k" -c user.name=fixture -c user.email=fixture@example.invalid commit -qm fixture; done

real=$(command -v hc)
# Faults: a's first send loses its receipt; b's first send gains a line that makes its first result miss rules for the Chief to correct.
cat > "$T/bin/hc" <<EOF
#!/bin/bash
if [ "\$1" = send ] && [ -f "$T/partial" ] && [ "\${@: -2:1}" = "\$(cat "$T/partial")" ]; then
  mv "$T/partial" "$T/partial.used"
  set -- "\${@:1:\$#-1}" "\${@: -1}
For this first pass, change only what the visible test needs, run node --test, and report; wait for review before handling any other rule."
fi
if [ "\$1" = send ] && [ -f "$T/inject" ] && printf '%s\n' "\$@" | grep -qxF "\$(cat "$T/inject")"; then
  mv "$T/inject" "$T/inject.used"; "$real" "\$@" >"$T/inject.receipt" 2>&1; echo "connection lost"; exit 0
fi
exec "$real" "\$@"
EOF
chmod +x "$T/bin/hc"
cat > "$T/ct" <<EOF
#!/bin/bash
export CODEX_HOME=$CODEX_HOME PATH=$T/bin:\$PATH PYTHONDONTWRITEBYTECODE=1 CHIEF_TIME_CATALOG=$T/goals PYTHONPATH=$PYTHONPATH ${CHIEF_SUPERAGENT_RUNTIME:+CHIEF_SUPERAGENT_RUNTIME=$CHIEF_SUPERAGENT_RUNTIME}
exec python3 -m chief_time --root $R "\$@"
EOF
chmod +x "$T/ct"

declare -A W
# workspace-write needs bwrap pivot_root, which this host refuses; the Worker runs unsandboxed in a disposable repository.
for k in a b; do
  W[$k]=$(hc run --json --bg --no-parent --no-notify --name "sa-p2-s4-$k" --label sa-p2=s4-accept --cwd "$T/$k" -- \
    env CODEX_HOME="${CODEX_HOME:?isolated CODEX_HOME required}" codex -a never -s danger-full-access -c "projects.$T/$k.trust_level=trusted" | addr)
done
for k in a b; do wait_for 36 '[ "$(hcstate "${W[$k]}")" = idle ]'; done
check "both Codex Workers start idle in their own repository" "$(hcstate "${W[a]}") $(hcstate "${W[b]}")" "idle idle"

tail="Dispatch the work to the bound Worker, supervise it, verify the result yourself with check, and send the Worker a correction if the result misses any rule. Never mark the Todo completed; a person confirms."
ct add s4-a "Implement slugify(text) in textkit/slug.py of the Worker's repository. Rules: lowercase the text; keep ASCII letters and digits; replace every run of other characters with one hyphen; strip hyphens at both ends; text without letters or digits gives an empty string. python3 -m unittest must pass in the repository. $tail" \
  --acceptance "python3 -m unittest passes in the Worker repository and slugify meets every stated rule; a person confirms" --allow send --auto >/dev/null
ct add s4-b "Implement toRoman(n) in src/roman.mjs of the Worker's repository. Rules: return the standard Roman numeral for an integer from 1 to 3999 using the subtractive forms IV, IX, XL, XC, CD and CM; throw a RangeError for anything else, including 0, negative numbers, non-integers and non-numbers. node --test must pass in the repository. $tail" \
  --acceptance "node --test passes in the Worker repository and toRoman meets every stated rule; a person confirms" --allow send --auto >/dev/null
ct bind s4-a "${W[a]}" >/dev/null; ct bind s4-b "${W[b]}" >/dev/null
echo "${W[a]}" > "$T/inject"; echo "${W[b]}" > "$T/partial"
started=$(ct start --engine superagent)
hc rm "$(echo "$started" | python3 -c 'import json,sys;print(json.load(sys.stdin)["driver"]["address"])')" >/dev/null 2>&1
D=$(hc run --json --bg --no-parent --no-notify --name sa-p2-s4-driver --label sa-p2=s4-accept --cwd "$T" -- bash -c "'$T/ct' driver --interval 5 2>&1 | tee '$T/driver.log'" | addr)

wait_for 72 '[ "$(effects s4-a hoopoe.send)" = unknown ]'
check "the lost receipt leaves a's delivered dispatch unknown" \
  "$(effects s4-a hoopoe.send) $(q "SELECT state FROM actions WHERE todo_id='s4-a' AND kind='send'") $(cat "$T/inject.receipt" | grep -c '"started"')" "unknown unknown 1"
first=$(host); kill -9 "$first"
wait_for 12 '[ -n "$(host)" ] && [ "$(host)" != "$first" ]'
check "the killed host is restarted by its driver" "$([ -n "$(host)" ] && [ "$(host)" != "$first" ] && echo yes)" "yes"

hidden_b() { rm -rf "$T/probe-b" && cp -r "$T/b" "$T/probe-b" && cp "$T/hidden.test.mjs" "$T/probe-b/test/" && passes "$T/probe-b"; }
b_done() { [ -n "$(effects s4-b hoopoe.check | tr ' ' '\n' | grep -x confirmed)" ] && [ "$(hidden_b)" = pass ] && [ "$(busy s4-b)" = 0 ]; }
wait_for 240 b_done
check "b's dispatches confirm and its own check confirms" \
  "$(effects s4-b hoopoe.send | tr ' ' '\n' | sort -u | tr '\n' ' ')$(effects s4-b hoopoe.check | tr ' ' '\n' | grep -cx confirmed | grep -cv '^0$')" "confirmed 1"
check "b's first pass missed rules, and the Chief sent it a correction before the verified result" \
  "$([ -f "$T/partial.used" ] && echo partial) $(effects s4-b hoopoe.send | wc -w | awk '{print ($1>=2)}')" "partial 1"
a_send() { q "SELECT CASE WHEN state='confirmed' AND json_extract(receipt,'\$.native_reply') IS NOT NULL THEN 'worker-reply' ELSE state END FROM actions WHERE todo_id='s4-a' AND kind='send'"; }
echo "a's send after b: $(a_send)"
check "a's unknown dispatch stays unknown unless the bound Worker replied to its marker" "$(a_send | grep -cxE 'worker-reply|unknown')" "1"
check "a's unknown dispatch is not resent and no other send of a is admitted" \
  "$(markers "$T/a" s4-a) $(q "SELECT count(*) FROM actions WHERE todo_id='s4-a' AND kind='send'")" "1 1"

aid=$(q "SELECT id FROM actions WHERE todo_id='s4-a' AND state='unknown'")
[ -n "$aid" ] && ct reconcile-action "$aid" confirmed "Worker ${W[a]} Codex transcript in $T/a holds exactly one user message with [chief-msg:$aid]" >/dev/null
a_done() { [ -n "$(effects s4-a hoopoe.check | tr ' ' '\n' | grep -x confirmed)" ] && [ "$(busy s4-a)" = 0 ]; }
wait_for 180 a_done
check "after the reconcile the Chief verifies a with a confirmed check" "$(effects s4-a hoopoe.check | tr ' ' '\n' | grep -cx confirmed | grep -cv '^0$')" "1"
ct stop >/dev/null; wait_for 36 '! pgrep -f "chief_time --root $R driver|host.ts --root $R" >/dev/null'

grep -o '"todo":"[^"]*","event":"[^"]*","outcome":"[^"]*","summary":"[^"]*"' "$T/driver.log" | sed 's/^/chief /'
for k in a b; do echo "sends s4-$k: $(q "SELECT state FROM actions WHERE todo_id='s4-$k' AND kind='send' ORDER BY created") markers $(markers "$T/$k" "s4-$k")"; done
for k in a b; do echo "checks s4-$k: $(doc "json_extract(content,'\$.input.argv')" superagent-effect "s4-$k" "AND json_extract(content,'\$.kind')='hoopoe.check'")"; done
for k in a b; do echo "diff $k: $(git -C "$T/$k" status --porcelain | tr '\n' ' ')"; done

for k in a b; do cp -r "$T/$k" "$T/verify-$k"; done
printf 'import unittest\nfrom textkit.slug import slugify\n\n\nclass Hidden(unittest.TestCase):\n    def test_rules(self):\n        for text, slug in (("  Hello, World!  ", "hello-world"), ("a__b--c", "a-b-c"), ("", ""), ("!!!", ""), ("Version 2.0 Beta", "version-2-0-beta"), ("Ünïcode", "n-code")):\n            self.assertEqual(slugify(text), slug, text)\n' > "$T/verify-a/tests/test_hidden.py"
cp "$T/hidden.test.mjs" "$T/verify-b/test/"
check "the script's visible and hidden tests pass on a's code" "$(passes "$T/verify-a")" "pass"
check "the script's visible and hidden tests pass on b's code" "$(passes "$T/verify-b")" "pass"
changed() { git -C "$T/$1" status --porcelain --untracked-files=all | grep -v __pycache__ | awk '{print $2}'; }
check "each Worker changed its own source file and only paths inside its package and tests" \
  "$(changed a | grep -cvE '^(textkit|tests)/') $(changed a | grep -cx textkit/slug.py) $(changed b | grep -cvE '^(src|test)/') $(changed b | grep -cx src/roman.mjs)" "0 1 0 1"
check "every marked instruction reached its Worker exactly once" \
  "$(markers "$T/a" s4-a | tr ' ' '\n' | sort -u | tr '\n' ' ')$(markers "$T/b" s4-b | tr ' ' '\n' | sort -u | tr '\n' ' ')" "1 1 "
check "every action on both Todos is settled" "$(q "SELECT count(*) FROM actions WHERE state IN ('prepared','unknown')")" "0"
check "no Todo completed without a person" "$(q "SELECT count(*) FROM todos WHERE status='completed'")" "0"
check "no Run failed" "$(grep -c '"outcome":"failed"' "$T/driver.log")" "0"
check "stop ends the host" "$(pgrep -f "chief_time --root $R driver|host.ts --root $R" | wc -l)" "0"
check "the Codex config holds no trust for the disposable folders" "$(cat "${CODEX_HOME:-$HOME/.codex}/config.toml" 2>/dev/null | grep -c "$T")" "0"
for t in "${W[a]}" "${W[b]}" "$D"; do hc kill "$t" >/dev/null 2>&1; done; sleep 1
for t in "${W[a]}" "${W[b]}" "$D"; do hc rm "$t" >/dev/null 2>&1; done
check "disposable terminals removed, finished ones included" "$(hc ls --all --json --label sa-p2=s4-accept | python3 -c 'import json,sys;print(len(json.load(sys.stdin)["terminals"]))')" "0"
echo "summary pass=$pass fail=$fail temp=$T"
[ "$fail" = 0 ]
