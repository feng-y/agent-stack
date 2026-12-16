#!/usr/bin/env bash
set -euo pipefail
[[ $# -eq 3 ]] || { echo "usage: $0 HOOPOE_WHEEL BOT_PREFIX NEW_WORK_DIRECTORY" >&2; exit 2; }
wheel="$1"
prefix="$2"
work="$3"
mkdir "$work"
python="${PYTHON:-python3}"
"$python" -m venv "$work/venv"
venv="$work/venv/bin"
"$venv/python" -m pip --disable-pip-version-check install --no-index --no-deps "$wheel" >/dev/null
cli="$venv/hoopoe-cli"
export HOOPOE_BOT_CLI="$prefix/node_modules/.bin/agent-stack-bot"
export XDG_STATE_HOME="$work/state" CHIEF_TIME_CATALOG="$work/catalog" CHIEF_HC="$work/unavailable-hc"
unset HC_TERMINAL_ID CHIEF_TIME_WEB_URL CLAUDE_CONFIG_DIR
"$cli" bot doctor >"$work/doctor.json"
"$cli" bot guide >"$work/guide.json"
"$cli" bot list >"$work/bots.json"
"$cli" install-skill --bot --home "$work/home" >"$work/skill.json"
"$cli" --version >"$work/canonical-version.txt"
"$venv/chief-time" --version >"$work/legacy-version.txt"
cmp "$work/canonical-version.txt" "$work/legacy-version.txt"
cat >"$work/request.json" <<'JSON'
{"requestId":"packaged-goal-proof","source":{"system":"smoke","conversation":"isolated"},"project":"Hoopoe packaging","title":"Verify delivery in a disposable environment","summary":"Persist the Goal without starting any service.","delegate":{"id":"local-proof","goal":"Read back the artifact version","acceptance":"Use the exact version and do not deploy","allow":[]}}
JSON
"$cli" handoff "$work/request.json" >"$work/first.json"
"$cli" handoff "$work/request.json" >"$work/repeated.json"
thread="$("$venv/python" -c 'import json,sys; print(json.load(open(sys.argv[1]))["thread"])' "$work/first.json")"
"$cli" thread-status "$thread" --request packaged-goal-proof >"$work/status.json"
"$cli" --goal "$thread" inspect local-proof >"$work/todo.json"
"$venv/python" - "$work" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
def read(name):
    return json.loads((root / f"{name}.json").read_text())
doctor, guide, skill = read("doctor"), read("guide"), read("skill")
assert doctor["ok"] and guide["protocol"] == doctor["protocol"]
assert "hoopoe-cli bot" in guide["guide"]
assert read("bots") == {"bots": []}
assert not skill["activated"]
codex = Path(skill["codex"])
assert codex == Path(skill["claude-code"]).resolve()
assert "hoopoe-cli bot guide" in (codex / "SKILL.md").read_text()
first, repeat, status = (read(n) for n in ("first", "repeated", "status"))
assert first["created"] and not repeat["created"]
assert first["thread"] == repeat["thread"] == status["thread"]
assert first["message"]["id"] == repeat["message"]["id"] == status["message"]["id"]
assert status["message"]["state"] == "queued" and status["web"] == "not_configured"
assert isinstance(read("todo"), dict)
print("Installed Hoopoe CLI: Bot guide, native Skill, Goal queue and replay pass")
PY
