#!/usr/bin/env bash
# Stage an account-mode rdr-gateway on a remote host over SSH.
#
# This script owns one staging-only systemd unit and a bounded set of staging
# directories. It never edits, stops or removes an existing production unit.
# It reads a private shell config file (see account-staging.env.example) and
# uses the same `rdr-gateway serve` entry point and systemd conventions as a
# normal deployment.
#
# Usage:
#   account-staging.sh preflight CONFIG
#   account-staging.sh stage     CONFIG
#   account-staging.sh status    CONFIG
#   account-staging.sh rollback  CONFIG
#
# `rollback` stops and removes only this staging unit. With PURGE=1 it also
# removes the versioned venv, config, registry and log directories. The wheel
# in ARTIFACT_DIR is always retained.
set -euo pipefail
umask 077

usage() {
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit 2
}

die() { printf 'error: %s\n' "$*" >&2; exit 1; }
note() { printf '==> %s\n' "$*" >&2; }

[[ $# -eq 2 ]] || usage
command=$1
config=$2
[[ -r "$config" ]] || die "cannot read config: $config"
[[ -f "$config" ]] || die "config is not a regular file: $config"

# The config is a shell fragment with deployment paths and public identifiers.
# Keep it outside the repository and mode 0600; never put tokens in it.
# shellcheck source=/dev/null
source "$config"

required=(SSH_TARGET REMOTE_ROOT VERSION WHEEL WHEEL_SHA256 AGENT_PORT MCP_PORT
          SERVICE LIVE_UNIT RUN_USER CONFIG_DIR REGISTRY_DIR OIDC_ISSUER AUDIENCE
          ACCOUNT_CLIENT_ID ACCOUNT_SUBJECTS TLS_CERT_SRC TLS_KEY_SRC
          HTTP_TLS_CERT_SRC HTTP_TLS_KEY_SRC CA_SRC)
for name in "${required[@]}"; do
    [[ -n "${!name:-}" ]] || die "missing $name in $config"
done
[[ ${#ACCOUNT_SUBJECTS[@]} -gt 0 ]] || die "ACCOUNT_SUBJECTS must contain at least one verified subject"
[[ ${#STAGE_ROOTS[@]} -gt 0 ]] || die "STAGE_ROOTS must list the allowed staging directories"
[[ ${#LIVE_ROOTS[@]} -gt 0 ]] || die "LIVE_ROOTS must list the production directories to protect"
[[ $VERSION =~ ^[A-Za-z0-9._+-]+$ ]] || die "VERSION contains unsupported characters"
[[ $WHEEL_SHA256 =~ ^[0-9a-fA-F]{64}$ ]] || die "WHEEL_SHA256 must be 64 hex characters"
[[ $RUN_USER =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]] || die "RUN_USER contains unsupported characters"

RUN_GROUP=${RUN_GROUP:-$RUN_USER}
EXTRAS=${EXTRAS:-mcp}
[[ $EXTRAS =~ ^[A-Za-z0-9_,.-]*$ ]] || die "EXTRAS contains unsupported characters"
[[ $RUN_GROUP =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]] || die "RUN_GROUP contains unsupported characters"
ARTIFACT_DIR=${ARTIFACT_DIR:-$REMOTE_ROOT/artifacts}
REMOTE_TLS_DIR=${REMOTE_TLS_DIR:-$CONFIG_DIR/tls}
REMOTE_CA=${REMOTE_CA:-$REMOTE_TLS_DIR/ca.pem}
REMOTE_AGENT_CERT=${REMOTE_AGENT_CERT:-$REMOTE_TLS_DIR/agent.pem}
REMOTE_AGENT_KEY=${REMOTE_AGENT_KEY:-$REMOTE_TLS_DIR/agent.key}
REMOTE_HTTP_CERT=${REMOTE_HTTP_CERT:-$REMOTE_TLS_DIR/http.pem}
REMOTE_HTTP_KEY=${REMOTE_HTTP_KEY:-$REMOTE_TLS_DIR/http.key}
PUBLIC_URL=${PUBLIC_URL:-https://127.0.0.1:${MCP_PORT}/mcp}
CHECK_HOST=${CHECK_HOST:-}
if [[ -z "$CHECK_HOST" ]]; then
    CHECK_HOST=$(python3 - "$PUBLIC_URL" <<'PY'
import sys
from urllib.parse import urlsplit

url = urlsplit(sys.argv[1])
if url.scheme != "https" or not url.hostname:
    raise SystemExit("PUBLIC_URL must be an https URL with a host")
print(url.hostname)
PY
    ) || die "cannot derive CHECK_HOST from PUBLIC_URL"
fi
[[ $CHECK_HOST =~ ^[A-Za-z0-9.-]+$ ]] || die "CHECK_HOST contains unsupported characters"
VENV=${VENV:-$REMOTE_ROOT/venv-$VERSION}
REGISTRY=${REGISTRY:-$REGISTRY_DIR/devices.json}
LOG_DIR=${LOG_DIR:-/var/log/$SERVICE}
SHARED_GLOBAL_ACCESS=${SHARED_GLOBAL_ACCESS:-}
INCOMING=$REMOTE_ROOT/.incoming
MARKER='# managed-by=rdr-account-staging.sh'
MARKER_FILE=.rdr-account-staging

# A staging unit is explicitly named and may only be removed when it carries
# this script's marker. SERVICE is the unit basename without `.service`.
[[ $SERVICE =~ ^[A-Za-z0-9_.@-]+-staging$ ]] || die "SERVICE must end with -staging (no .service suffix)"
[[ "$SERVICE.service" != "$LIVE_UNIT" ]] || die "SERVICE must differ from LIVE_UNIT"
[[ $LIVE_UNIT =~ ^[A-Za-z0-9_.@-]+\.service$ ]] || die "LIVE_UNIT must be a .service name"
UNIT_PATH=/etc/systemd/system/$SERVICE.service

safe_value() {
    local name=$1 value=$2
    [[ -n $value ]] || die "$name must not be empty"
    [[ $value != *[[:cntrl:]]* ]] || die "$name contains control characters"
    [[ $value != *'"'* ]] || die "$name contains a double quote"
    [[ $value != *'%'* ]] || die "$name contains a systemd specifier (%)"
}

safe_path() {
    local name=$1 value=$2
    safe_value "$name" "$value"
    [[ $value == /* ]] || die "$name must be an absolute path"
    [[ $value != *[[:space:]]* ]] || die "$name must not contain whitespace"
    case "/$value/" in
        *'/../'*|*'/./'*) die "$name must not contain . or .. components" ;;
    esac
}

for pair in "OIDC_ISSUER:$OIDC_ISSUER" "AUDIENCE:$AUDIENCE" "PUBLIC_URL:$PUBLIC_URL"; do
    safe_value "${pair%%:*}" "${pair#*:}"
done
for client in "${ACCOUNT_CLIENT_ID[@]}"; do
    safe_value "ACCOUNT_CLIENT_ID entry" "$client"
done
for subject in "${ACCOUNT_SUBJECTS[@]}"; do
    safe_value "ACCOUNT_SUBJECTS entry" "$subject"
done
for path_name in REMOTE_ROOT ARTIFACT_DIR VENV CONFIG_DIR REGISTRY_DIR REGISTRY LOG_DIR; do
    safe_path "$path_name" "${!path_name}"
done
for path_name in REMOTE_TLS_DIR REMOTE_CA REMOTE_AGENT_CERT REMOTE_AGENT_KEY \
                 REMOTE_HTTP_CERT REMOTE_HTTP_KEY; do
    safe_path "$path_name" "${!path_name}"
done
for root in "${STAGE_ROOTS[@]}" "${LIVE_ROOTS[@]}"; do
    safe_path "root entry" "$root"
done
[[ $REMOTE_ROOT != */ ]] || die "REMOTE_ROOT must not end with /"
case "$VENV" in
    "$REMOTE_ROOT"/*) ;;
    *) die "VENV must be under REMOTE_ROOT so rollback cannot purge an unrelated path" ;;
esac
case "$ARTIFACT_DIR" in
    "$REMOTE_ROOT"/*) ;;
    *) die "ARTIFACT_DIR must be under REMOTE_ROOT so rollback retains it safely" ;;
esac
for root in "${STAGE_ROOTS[@]}"; do
    case "$root" in
        /|/etc|/var|/opt|/usr|/home|/root|/tmp)
            die "STAGE_ROOTS entry is too broad: $root" ;;
    esac
done

STAGE_ROOTS_JOINED=$(printf '%s\n' "${STAGE_ROOTS[@]}")
LIVE_ROOTS_JOINED=$(printf '%s\n' "${LIVE_ROOTS[@]}")

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15
          -o StrictHostKeyChecking=yes)
copy_to() { scp -q "${SSH_OPTS[@]}" "$1" "$SSH_TARGET:$2"; }

# Pass every value as a %q-quoted shell assignment on stdin. OpenSSH joins
# command arguments with spaces and loses boundaries, so arguments are never
# passed on the ssh command line.
remote_script() {
    local script=$1
    shift
    {
        printf 'set -euo pipefail\n'
        local i=0 value
        for value in "$@"; do
            i=$((i + 1))
            printf 'arg%d=%q\n' "$i" "$value"
        done
        printf '%s\n' "$script"
    } | ssh "${SSH_OPTS[@]}" "$SSH_TARGET" bash -s
}

hash_file() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    else
        shasum -a 256 "$1" | awk '{print $1}'
    fi
}

check_local() {
    [[ -f "$WHEEL" ]] || die "wheel not found: $WHEEL"
    local actual
    actual=$(hash_file "$WHEEL")
    [[ "$actual" == "$WHEEL_SHA256" ]] || die "wheel SHA-256 mismatch: got $actual"
    local src
    for src in "$TLS_CERT_SRC" "$TLS_KEY_SRC" "$HTTP_TLS_CERT_SRC" "$HTTP_TLS_KEY_SRC" "$CA_SRC"; do
        [[ -r "$src" ]] || die "certificate input not readable: $src"
    done
}

remote_check() {
    local require_markers=$1
    remote_script "$(cat <<'REMOTE'
service=$arg1; live_unit=$arg2; stage_roots_text=$arg3; live_roots_text=$arg4
remote_root=$arg5; artifact_dir=$arg6; venv=$arg7; config_dir=$arg8
registry_dir=$arg9; registry=$arg10; log_dir=$arg11; tls_dir=$arg12
ca=$arg13; agent_cert=$arg14; agent_key=$arg15; http_cert=$arg16; http_key=$arg17
unit_path=$arg18; require_markers=$arg19

command -v python3 >/dev/null || { echo "python3 missing" >&2; exit 1; }
command -v systemctl >/dev/null || { echo "systemctl missing" >&2; exit 1; }

mapfile -t stage_roots <<< "$stage_roots_text"
mapfile -t live_roots <<< "$live_roots_text"

realpath_m() {
    python3 - "$1" <<'PY'
import os, sys
print(os.path.realpath(sys.argv[1]))
PY
}
under() {
    local path=${1%/} root=${2%/}
    [[ $path == "$root" || $path == "$root/"* ]]
}
[[ $service == *-staging ]] || { echo "not a staging unit: $service" >&2; exit 1; }
[[ "$service.service" != "$live_unit" ]] || { echo "staging unit equals live unit" >&2; exit 1; }

for root in "${stage_roots[@]}"; do
    root=$(realpath_m "$root")
    for live in "${live_roots[@]}"; do
        live=$(realpath_m "$live")
        if under "$root" "$live" || under "$live" "$root"; then
            echo "staging root overlaps a live root: $root <-> $live" >&2
            exit 1
        fi
    done
done

for path in "$remote_root" "$artifact_dir" "$venv" "$config_dir" "$registry_dir" \
            "$registry" "$log_dir" "$tls_dir" "$ca" "$agent_cert" "$agent_key" \
            "$http_cert" "$http_key"; do
    resolved=$(realpath_m "$path")
    allowed=0
    for root in "${stage_roots[@]}"; do
        root=$(realpath_m "$root")
        under "$resolved" "$root" && allowed=1
    done
    [[ $allowed == 1 ]] || { echo "path outside staging roots: $path -> $resolved" >&2; exit 1; }
    for live in "${live_roots[@]}"; do
        live=$(realpath_m "$live")
        if under "$resolved" "$live" || under "$live" "$resolved"; then
            echo "path overlaps a live root: $path <-> $live" >&2
            exit 1
        fi
    done
done

for live in "${live_roots[@]}"; do
    live=$(realpath_m "$live")
    if under "$unit_path" "$live" || under "$live" "$unit_path"; then
        echo "unit path overlaps a live root: $unit_path <-> $live" >&2
        exit 1
    fi
done

if [[ -L $unit_path ]]; then
    echo "unit path is a symlink: $unit_path" >&2
    exit 1
fi
if [[ -e $unit_path ]]; then
    grep -qxF '# managed-by=rdr-account-staging.sh' "$unit_path" ||
        { echo "existing unit is not owned by this script: $unit_path" >&2; exit 1; }
else
    if systemctl cat "$service" >/dev/null 2>&1; then
        echo "a unit with this name exists outside $unit_path" >&2
        exit 1
    fi
fi

if [[ $require_markers == 1 ]]; then
    for dir in "$remote_root" "$config_dir" "$registry_dir" "$log_dir"; do
        if [[ -d $dir ]] && [[ -n $(ls -A "$dir") ]]; then
            [[ -f $dir/.rdr-account-staging ]] ||
                { echo "non-empty staging directory without marker: $dir" >&2; exit 1; }
        fi
    done
fi
REMOTE
)" "$SERVICE" "$LIVE_UNIT" "$STAGE_ROOTS_JOINED" "$LIVE_ROOTS_JOINED" \
        "$REMOTE_ROOT" "$ARTIFACT_DIR" "$VENV" "$CONFIG_DIR" "$REGISTRY_DIR" \
        "$REGISTRY" "$LOG_DIR" "$REMOTE_TLS_DIR" "$REMOTE_CA" "$REMOTE_AGENT_CERT" \
        "$REMOTE_AGENT_KEY" "$REMOTE_HTTP_CERT" "$REMOTE_HTTP_KEY" "$UNIT_PATH" \
        "$require_markers"
}

preflight() {
    check_local
    remote_check 0
    remote_script "$(cat <<'REMOTE'
run_user=$arg1; agent_port=$arg2; mcp_port=$arg3
[[ $(id -u) -eq 0 ]] || { echo "remote SSH user must be root" >&2; exit 1; }
command -v python3 >/dev/null || { echo "python3 missing" >&2; exit 1; }
command -v systemctl >/dev/null || { echo "systemctl missing" >&2; exit 1; }
command -v openssl >/dev/null || { echo "openssl missing" >&2; exit 1; }
command -v curl >/dev/null || { echo "curl missing" >&2; exit 1; }
command -v ss >/dev/null || { echo "ss missing" >&2; exit 1; }
command -v journalctl >/dev/null || { echo "journalctl missing" >&2; exit 1; }
command -v runuser >/dev/null || { echo "runuser missing" >&2; exit 1; }
python3 - <<'PY'
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else "Python >= 3.10 required")
PY
getent passwd "$run_user" >/dev/null || { echo "run user does not exist: $run_user" >&2; exit 1; }
for port in "$agent_port" "$mcp_port"; do
    if ss -ltnH | awk -v p=":$port" '$4 ~ p"$" {found=1} END{exit !found}'; then
        echo "port already in use: $port" >&2; exit 1
    fi
done
avail=$(df -Pm / | awk 'NR==2 {print $4}')
[[ $avail -ge 256 ]] || { echo "less than 256 MiB free on /" >&2; exit 1; }
echo "preflight: PASS (root, python, systemd, ports free, ${avail} MiB free)"
REMOTE
)" "$RUN_USER" "$AGENT_PORT" "$MCP_PORT"
}

write_unit() {
    local unit=$1
    {
        printf '%s\n' "$MARKER"
        printf '[Unit]\n'
        printf 'Description=RDR account Gateway staging (%s)\n' "$VERSION"
        printf 'After=network-online.target\nWants=network-online.target\n\n'
        printf '[Service]\n'
        printf 'Type=simple\nUser=%s\nGroup=%s\n' "$RUN_USER" "$RUN_GROUP"
        printf 'WorkingDirectory=%s\nUMask=0077\n' "$REGISTRY_DIR"
        printf 'Environment=PYTHONUNBUFFERED=1\n'
        printf 'ExecStart="%s/bin/rdr-gateway" serve' "$VENV"
        printf ' --registry "%s"' "$REGISTRY"
        printf ' --agent-listen "127.0.0.1:%s"' "$AGENT_PORT"
        printf ' --tls-cert "%s" --tls-key "%s"' "$REMOTE_AGENT_CERT" "$REMOTE_AGENT_KEY"
        printf ' --http-listen "127.0.0.1:%s"' "$MCP_PORT"
        printf ' --http-tls-cert "%s" --http-tls-key "%s"' "$REMOTE_HTTP_CERT" "$REMOTE_HTTP_KEY"
        printf ' --public-url "%s"' "$PUBLIC_URL"
        printf ' --oidc-issuer "%s" --audience "%s"' "$OIDC_ISSUER" "$AUDIENCE"
        local client subject
        for client in "${ACCOUNT_CLIENT_ID[@]}"; do
            printf ' --account-client-id "%s"' "$client"
        done
        for subject in "${ACCOUNT_SUBJECTS[@]}"; do
            printf ' --account-subject "%s"' "$subject"
        done
        printf '\n'
        printf 'Restart=on-failure\nRestartSec=3\nTimeoutStopSec=20\n'
        printf 'NoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\nProtectHome=true\n'
        printf 'ReadWritePaths="%s"\n' "$REGISTRY_DIR"
        printf '\n[Install]\nWantedBy=multi-user.target\n'
    } > "$unit"
}

stage() {
    preflight
    local unit
    unit=$(mktemp "${TMPDIR:-/tmp}/rdr-account-staging.XXXXXX")
    write_unit "$unit"

    note "creating staging directories and temporary incoming area"
    remote_script "$(cat <<'REMOTE'
remote_root=$arg1; artifact_dir=$arg2; config_dir=$arg3; tls_dir=$arg4
registry_dir=$arg5; log_dir=$arg6
install -d -m 0755 "$remote_root"
install -d -m 0755 "$artifact_dir"
install -d -m 0750 "$config_dir" "$tls_dir"
install -d -m 0700 "$registry_dir" "$log_dir"
rm -rf "$remote_root/.incoming"
install -d -m 0700 "$remote_root/.incoming"
printf 'rdr-account-staging.sh\n' > "$remote_root/.rdr-account-staging"
printf 'rdr-account-staging.sh\n' > "$config_dir/.rdr-account-staging"
printf 'rdr-account-staging.sh\n' > "$registry_dir/.rdr-account-staging"
printf 'rdr-account-staging.sh\n' > "$log_dir/.rdr-account-staging"
chmod 0600 "$remote_root/.rdr-account-staging" "$config_dir/.rdr-account-staging" \
    "$registry_dir/.rdr-account-staging" "$log_dir/.rdr-account-staging"
REMOTE
)" "$REMOTE_ROOT" "$ARTIFACT_DIR/$VERSION" "$CONFIG_DIR" "$REMOTE_TLS_DIR" \
        "$REGISTRY_DIR" "$LOG_DIR"

    note "copying candidate wheel and TLS material"
    copy_to "$WHEEL" "$ARTIFACT_DIR/$VERSION/$(basename "$WHEEL")"
    copy_to "$TLS_CERT_SRC" "$INCOMING/agent.pem"
    copy_to "$TLS_KEY_SRC" "$INCOMING/agent.key"
    copy_to "$HTTP_TLS_CERT_SRC" "$INCOMING/http.pem"
    copy_to "$HTTP_TLS_KEY_SRC" "$INCOMING/http.key"
    copy_to "$CA_SRC" "$INCOMING/ca.pem"
    copy_to "$unit" "$INCOMING/$SERVICE.service"

    note "installing candidate wheel into $VENV"
    remote_script "$(cat <<'REMOTE'
wheel=$arg1; digest=$arg2; venv=$arg3; extras=$arg4; version=$arg5; run_user=$arg6
run_group=$arg7; registry=$arg8; registry_dir=$arg9; config_dir=$arg10; tls_dir=$arg11
agent_cert=$arg12; agent_key=$arg13; http_cert=$arg14; http_key=$arg15; ca=$arg16
service=$arg17; global_access=$arg18; incoming=$arg19; unit_path=$arg20

actual=$(python3 - "$wheel" <<'PY'
import hashlib, sys
print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest())
PY
)
[[ "$actual" == "$digest" ]] || { echo "remote wheel hash mismatch" >&2; exit 1; }
if [[ -e "$venv" ]]; then
    echo "venv already exists: $venv (use a new VERSION or roll back first)" >&2
    exit 1
fi
(
    umask 022
    python3 -m venv "$venv"
    "$venv/bin/python" -m pip install --disable-pip-version-check --quiet "$wheel[$extras]"
)
runuser -u "$run_user" -g "$run_group" -- "$venv/bin/python" -c 'import rdr, rdr.gateway, sys; assert rdr.__version__ == sys.argv[1]' "$version"
runuser -u "$run_user" -g "$run_group" -- "$venv/bin/rdr-gateway" --help >/dev/null
echo "service-user preflight: PASS"

for path in "$agent_cert" "$agent_key" "$http_cert" "$http_key" "$ca"; do
    [[ ! -L $path ]] || { echo "refusing symlink target: $path" >&2; exit 1; }
done
chown root:"$run_group" "$config_dir" "$tls_dir"
chmod 0750 "$config_dir" "$tls_dir"
install -m 0640 -o root -g "$run_group" "$incoming/agent.pem" "$agent_cert"
install -m 0640 -o root -g "$run_group" "$incoming/agent.key" "$agent_key"
install -m 0640 -o root -g "$run_group" "$incoming/http.pem" "$http_cert"
install -m 0640 -o root -g "$run_group" "$incoming/http.key" "$http_key"
install -m 0640 -o root -g "$run_group" "$incoming/ca.pem" "$ca"
chown "$run_user":"$run_group" "$registry_dir"
chmod 0700 "$registry_dir"
if [[ ! -e "$registry" ]]; then
    printf '{"devices": {}}\n' > "$registry"
fi
chown "$run_user":"$run_group" "$registry"
chmod 0600 "$registry"
if [[ -n "$global_access" ]]; then
    [[ -r "$global_access" ]] || { echo "global access config missing: $global_access" >&2; exit 1; }
else
    printf '{"tokens": []}\n' > "$config_dir/empty-global.json"
    chown root:"$run_group" "$config_dir/empty-global.json"
    chmod 0640 "$config_dir/empty-global.json"
fi
if [[ -e "$unit_path" ]]; then
    grep -qxF '# managed-by=rdr-account-staging.sh' "$unit_path" ||
        { echo "existing unit is not owned by this script: $unit_path" >&2; exit 1; }
fi
install -m 0644 -o root -g root "$incoming/$service.service" "$unit_path"
rm -rf "$incoming"
echo "install: PASS ($("$venv/bin/python" -c 'import rdr; print(rdr.__version__)'))"
REMOTE
)" "$ARTIFACT_DIR/$VERSION/$(basename "$WHEEL")" "$WHEEL_SHA256" "$VENV" "$EXTRAS" \
        "$VERSION" "$RUN_USER" "$RUN_GROUP" "$REGISTRY" "$REGISTRY_DIR" "$CONFIG_DIR" \
        "$REMOTE_TLS_DIR" "$REMOTE_AGENT_CERT" "$REMOTE_AGENT_KEY" "$REMOTE_HTTP_CERT" \
        "$REMOTE_HTTP_KEY" "$REMOTE_CA" "$SERVICE" "$SHARED_GLOBAL_ACCESS" \
        "$INCOMING" "$UNIT_PATH"

    note "starting $SERVICE"
    remote_script "$(cat <<'REMOTE'
service=$arg1; agent_port=$arg2; mcp_port=$arg3; ca=$arg4; check_host=$arg5
systemctl daemon-reload
if systemctl is-active --quiet "$service"; then
    systemctl restart "$service"
else
    systemctl enable --now "$service"
fi
for _ in $(seq 1 20); do
    if systemctl is-active --quiet "$service" &&
       ss -ltnH | awk -v a=":$agent_port" -v m=":$mcp_port" '$4 ~ a"$" || $4 ~ m"$" {seen++} END{exit !(seen>=2)}'; then
        break
    fi
    sleep 1
done
systemctl is-active --quiet "$service" || { journalctl -u "$service" -n 30 --no-pager >&2; exit 1; }
code=$(curl --silent --show-error --cacert "$ca" \
    --resolve "$check_host:$mcp_port:127.0.0.1" \
    --output /dev/null --write-out '%{http_code}' \
    "https://$check_host:$mcp_port/account")
[[ "$code" == "401" ]] || { echo "unauthenticated /account returned $code, expected 401" >&2; exit 1; }
echo | openssl s_client -connect "127.0.0.1:$agent_port" -servername "$check_host" \
    -verify_hostname "$check_host" -CAfile "$ca" -verify_return_error 2>/dev/null |
    grep -q 'Verify return code: 0'
echo "start: PASS (unit active, listeners open, unauthenticated requests rejected, TLS verified)"
REMOTE
)" "$SERVICE" "$AGENT_PORT" "$MCP_PORT" "$REMOTE_CA" "$CHECK_HOST"
    rm -f "$unit"
}

status() {
    remote_check 0
    remote_script "$(cat <<'REMOTE'
service=$arg1; agent_port=$arg2; mcp_port=$arg3; ca=$arg4; registry=$arg5; check_host=$arg6
printf 'unit: active=%s unit-file=%s\n' \
    "$(systemctl show -p ActiveState --value "$service" 2>/dev/null)" \
    "$(systemctl show -p UnitFileState --value "$service" 2>/dev/null)"
printf 'listeners: '
ss -ltnH | awk -v a=":$agent_port" -v m=":$mcp_port" '$4 ~ a"$" || $4 ~ m"$" {printf "%s ", $4} END{print ""}'
if [[ -r "$ca" ]]; then
    printf 'unauthenticated /account: '
    curl --silent --show-error --cacert "$ca" \
        --resolve "$check_host:$mcp_port:127.0.0.1" \
        --output /dev/null --write-out '%{http_code}\n' \
        "https://$check_host:$mcp_port/account" || true
fi
if [[ -r "$registry" ]]; then
    printf 'registry devices: '
    python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1])).get("devices", {})))' "$registry"
fi
REMOTE
)" "$SERVICE" "$AGENT_PORT" "$MCP_PORT" "$REMOTE_CA" "$REGISTRY" "$CHECK_HOST"
}

rollback() {
    remote_check 1
    remote_script "$(cat <<'REMOTE'
service=$arg1; purge=$arg2; venv=$arg3; config_dir=$arg4; registry_dir=$arg5
log_dir=$arg6; remote_root=$arg7; unit_path=$arg8; incoming=$arg9
if [[ -e "$unit_path" ]]; then
    grep -qxF '# managed-by=rdr-account-staging.sh' "$unit_path" ||
        { echo "refusing to remove unowned unit: $unit_path" >&2; exit 1; }
    systemctl disable --now "$service" || true
    rm -f "$unit_path"
    systemctl daemon-reload
    systemctl reset-failed "$service" 2>/dev/null || true
    echo "rollback: staging unit stopped and removed"
else
    echo "rollback: no staging unit installed"
fi
if [[ "$purge" == "1" ]]; then
    if [[ -e "$remote_root" ]]; then
        [[ -f "$remote_root/.rdr-account-staging" ]] ||
            { echo "refusing purge without $remote_root marker" >&2; exit 1; }
    fi
    for dir in "$config_dir" "$registry_dir" "$log_dir"; do
        if [[ -e "$dir" ]]; then
            [[ -f "$dir/.rdr-account-staging" ]] ||
                { echo "refusing purge without marker: $dir" >&2; exit 1; }
        fi
    done
    rm -rf "$venv" "$incoming" "$config_dir" "$registry_dir" "$log_dir"
    echo "rollback: purged versioned venv, config, registry and log directories"
fi
REMOTE
)" "$SERVICE" "${PURGE:-0}" "$VENV" "$CONFIG_DIR" "$REGISTRY_DIR" "$LOG_DIR" \
        "$REMOTE_ROOT" "$UNIT_PATH" "$INCOMING"
}

case "$command" in
    preflight) preflight ;;
    stage) stage ;;
    status) status ;;
    rollback) rollback ;;
    *) usage ;;
esac
