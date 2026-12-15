#!/usr/bin/env bash
# Versioned wheel upgrade of the existing Linux systemd account Gateway.
# No changes to registry, authentication, TLS, device Runtime or Relay.
# Usage:
#   account-gateway-release.sh stage WHEEL SHA256 COMMIT
#   account-gateway-release.sh preflight COMMIT
#   account-gateway-release.sh activate COMMIT EXPECTED_OLD_VENV HTTPS_MCP_URL
#   account-gateway-release.sh rollback COMMIT HTTPS_MCP_URL
# EXPECTED_OLD_VENV is a basename, e.g. venv-main-0123456.
set -euo pipefail
umask 077

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
service=rdr-account-gateway.service
base=/opt/rdr-account-gateway
unit=/etc/systemd/system/$service
backup_dir=/var/backups/rdr-auth0
[[ $(id -u) == 0 ]] || die 'run on the Gateway host as root'
[[ -f "$unit" && ! -L "$unit" ]] || die 'expected a regular account Gateway unit'
[[ $(systemctl show -p FragmentPath --value "$service") == "$unit" ]] || die 'unexpected unit fragment'
[[ -z $(systemctl show -p DropInPaths --value "$service") ]] || die 'inspect unit drop-ins before deployment'
user=$(systemctl show -p User --value "$service")
group=$(systemctl show -p Group --value "$service")
[[ -n "$user" && "$user" != root ]] || die 'expected a non-root service user'
[[ -n "$group" ]] || group=$(id -gn "$user")
command -v runuser >/dev/null || die 'runuser required'
exec 9>/run/lock/rdr-account-gateway-release.lock
flock -n 9 || die 'another account Gateway release is active'

commit_path() {
    [[ $1 =~ ^[0-9a-f]{7,40}$ ]] || die 'COMMIT must be 7–40 lowercase hex characters'
    candidate=$base/venv-main-$1
    artifact=$base/artifacts/main-$1
    backup=$backup_dir/rdr-account-gateway.before-main-$1.service
}

# Edit exactly the executable's venv prefix, not arbitrary service arguments.
# Reject ambiguous/nonstandard ExecStart rather than rewriting it heuristically.
unit_venv() {
    python3 - "$1" "$base" "${2:-}" <<'PY'
from pathlib import Path
import re, sys

p, base, target = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
text = p.read_text()
lines = text.splitlines(keepends=True)
starts = [(i, line) for i, line in enumerate(lines) if line.startswith("ExecStart=")]
if len(starts) != 1:
    raise SystemExit("expected exactly one ExecStart")
i, line = starts[0]
m = re.match(r'^ExecStart=(?P<quote>"?)(?P<venv>' + re.escape(base)
             + r'/venv-[A-Za-z0-9._-]+)/bin/(?:python(?:[0-9.]+)?|rdr-gateway)'
               r'(?P=quote)(?=\s|$)', line)
if not m or line.rstrip().endswith("\\"):
    raise SystemExit("unsupported account Gateway ExecStart")
if target:
    start, end = m.span("venv")
    lines[i] = line[:start] + target + line[end:]
    p.write_text("".join(lines))
else:
    print(m.group("venv"))
PY
}

service_preflight() {
    local venv=$1
    [[ -d "$venv" && ! -L "$venv" ]] || die 'candidate venv missing or symlinked'
    # Import and entry point must run as the effective service identity,
    # not just root. This catches directory traversal and package permissions.
    runuser -u "$user" -g "$group" -- "$venv/bin/python" -c 'import rdr, rdr.gateway; print("service-user import: PASS", rdr.__version__)'
    runuser -u "$user" -g "$group" -- "$venv/bin/rdr-gateway" --help >/dev/null
    printf 'service-user entry point: PASS (%s:%s)\n' "$user" "$group"
}

check_artifact() {
    [[ -f "$artifact/COMMIT" && $(cat "$artifact/COMMIT") == "$1" ]] || die 'candidate is not staged'
    (cd "$artifact" && sha256sum --strict -c SHA256SUMS)
}

validate_url() { [[ $1 == https://* ]] || die 'HTTPS MCP URL required'; }
health_once() {
    local code
    systemctl is-active --quiet "$service" || return 1
    code=$(curl --silent --max-time 3 --proto '=https' --output /dev/null \
        --write-out '%{http_code}' -X POST "$1" \
        -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
        --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}') || return 1
    [[ "$code" == 401 ]]
}
wait_healthy() {
    local i
    for i in $(seq 1 15); do
        if health_once "$1"; then return 0; fi
        sleep 1
    done
    return 1
}

tmp=
switching=0
health_url=
replace_unit() {
    # The temporary file inherits the original mode/owner and stays on the
    # same filesystem; replace atomically, including rollback.
    tmp=$(mktemp "$unit.release.XXXXXX") || return 1
    cp -p "$unit" "$tmp" || return 1
    if [[ $1 == backup ]]; then
        cat "$backup" > "$tmp" || return 1
    else
        unit_venv "$tmp" "$candidate" || return 1
    fi
    mv -f "$tmp" "$unit" || return 1
    tmp=
}
restore() {
    replace_unit backup && systemctl daemon-reload && \
        systemctl restart "$service" && wait_healthy "$health_url"
}
cleanup() {
    local rc=$?
    trap - EXIT
    if [[ -n "$tmp" ]]; then
        rm -f -- "$tmp"
        tmp=
    fi
    if [[ $switching == 1 ]]; then
        printf 'activation failed; restoring previous unit\n' >&2
        if restore; then
            printf 'rollback: PASS\n' >&2
        else
            printf 'rollback: FAILED; check service from independent access\n' >&2
        fi
        rc=1
    fi
    [[ -z "$tmp" ]] || rm -f -- "$tmp"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

case "${1:-}" in
    stage)
        [[ $# == 4 ]] || die 'usage: stage WHEEL SHA256 COMMIT'
        wheel=$2; digest=$3; commit=$4
        commit_path "$commit"
        [[ $digest =~ ^[0-9a-f]{64}$ && -f "$wheel" ]] || die 'invalid wheel or SHA256'
        [[ $(basename "$wheel") =~ ^rdr_runtime-[A-Za-z0-9._+-]+\.whl$ ]] || die 'unexpected wheel filename'
        [[ $(sha256sum "$wheel" | awk '{print $1}') == "$digest" ]] || die 'wheel SHA256 mismatch'
        [[ ! -e "$candidate" && ! -L "$candidate" && ! -e "$artifact" && ! -L "$artifact" ]] || die 'release paths already exist'
        install -d -m 0755 "$artifact"
        target=$artifact/$(basename "$wheel")
        cp "$wheel" "$target"
        printf '%s  %s\n' "$digest" "$(basename "$target")" > "$artifact/SHA256SUMS"
        (cd "$artifact" && sha256sum --strict -c SHA256SUMS)
        # Only the public executable environment uses a normal install umask;
        # config, credentials and registry keep their existing permissions.
        (
            umask 022
            python3 -m venv "$candidate"
            "$candidate/bin/python" -m pip install --disable-pip-version-check --quiet "$target[mcp]"
        )
        service_preflight "$candidate"
        printf '%s\n' "$commit" > "$artifact/COMMIT"
        printf 'staged %s; live unit unchanged\n' "$commit"
        ;;
    preflight)
        [[ $# == 2 ]] || die 'usage: preflight COMMIT'
        commit_path "$2"
        service_preflight "$candidate"
        ;;
    activate)
        [[ $# == 4 ]] || die 'usage: activate COMMIT EXPECTED_OLD_VENV HTTPS_MCP_URL'
        commit_path "$2"; health_url=$4
        validate_url "$health_url"
        old=$(unit_venv "$unit")
        [[ $(basename "$old") == "$3" && "$old" != "$candidate" ]] || die 'active version changed'
        [[ ! -e "$backup" && ! -L "$backup" ]] || die 'rollback backup already exists; inspect previous activation'
        check_artifact "$2"
        service_preflight "$candidate"
        service_preflight "$old"
        health_once "$health_url" || die 'current Gateway is not healthy; no switch'
        [[ -d "$backup_dir" ]] || install -d -m 0700 "$backup_dir"
        install -m 0600 "$unit" "$backup"
        switching=1
        replace_unit candidate
        systemctl daemon-reload
        systemctl restart "$service"
        wait_healthy "$health_url" || die 'candidate health check failed'
        switching=0
        printf 'activated %s; HTTP 401; rollback backup %s\n' "$2" "$backup"
        ;;
    rollback)
        [[ $# == 3 ]] || die 'usage: rollback COMMIT HTTPS_MCP_URL'
        commit_path "$2"; health_url=$3
        validate_url "$health_url"
        [[ $(unit_venv "$unit") == "$candidate" && -f "$backup" && ! -L "$backup" ]] || die 'release or rollback backup mismatch'
        service_preflight "$(unit_venv "$backup")"
        restore || die 'rollback health check failed'
        printf 'rollback: PASS\n'
        ;;
    *) die 'expected stage, preflight, activate or rollback' ;;
esac
