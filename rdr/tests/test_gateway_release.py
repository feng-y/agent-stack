"""Exercise the release transaction against an isolated unit and fake systemctl."""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not shutil.which("flock") or not shutil.which("sha256sum"),
    reason="Linux account Gateway release tooling",
)
SOURCE = Path(__file__).resolve().parents[1] / "scripts/account-gateway-release.sh"
OLD = "c5658f9"
NEW = "37f3e56"


@pytest.fixture
def release(tmp_path):
    base = tmp_path / "gateway"
    unit = tmp_path / "rdr-account-gateway.service"
    backups = tmp_path / "backups"
    calls = tmp_path / "restarts"
    fake = tmp_path / "bin"
    fake.mkdir()
    original = (
        "[Service]\nUser=fixture\nGroup=fixture\n"
        f"ExecStart={base}/venv-main-{OLD}/bin/python -m rdr.gateway serve --port 8040\n"
    )
    unit.write_text(original)
    for commit in (OLD, NEW):
        (base / f"venv-main-{commit}/bin").mkdir(parents=True)
    art = base / f"artifacts/main-{NEW}"
    art.mkdir(parents=True)
    wheel = art / "rdr_runtime-fixture.whl"
    wheel.write_bytes(b"fixture wheel")
    (art / "COMMIT").write_text(NEW + "\n")
    (art / "SHA256SUMS").write_text(hashlib.sha256(wheel.read_bytes()).hexdigest() + "  " + wheel.name + "\n")
    # Only the fixture copy substitutes paths. The production script remains fixed.
    script = tmp_path / "release.sh"
    script.write_text(
        SOURCE.read_text()
        .replace("base=/opt/rdr-account-gateway", f"base={base}")
        .replace("unit=/etc/systemd/system/$service", f"unit={unit}")
        .replace("backup_dir=/var/backups/rdr-auth0", f"backup_dir={backups}")
        .replace("/run/lock/rdr-account-gateway-release.lock", str(tmp_path / "lock"))
    )

    def executable(name, body):
        path = fake / name
        path.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
        path.chmod(0o755)

    executable("id", 'echo 0')
    executable("runuser", '''
[[ "$1 $2 $3 $4 $5" == "-u fixture -g fixture --" ]] || exit 99
if [[ "${DENY_PREFLIGHT:-0}" == 1 && "$6" == *venv-main-37f3e56/* ]]; then echo "fixture candidate permission denied" >&2; exit 13; fi
''')
    executable("systemctl", '''
case "$1" in
show)
  case "$3" in
    FragmentPath) echo "$UNIT";;
    DropInPaths) echo "";;
    User|Group) echo fixture;;
    *) exit 99;;
  esac;;
restart)
  cat "$UNIT" >> "$CALLS"
  if [[ "${FAIL_RESTART:-0}" == 1 ]] && grep -q 'venv-main-37f3e56/' "$UNIT"; then exit 1; fi;;
daemon-reload|is-active) :;;
*) exit 99;;
esac
''')
    executable("curl", 'printf 401')
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", UNIT=str(unit), CALLS=str(calls))

    env.pop("BASH_ENV", None)
    env.pop("ENV", None)

    def run(*args, **overrides):
        return subprocess.run(
            ["bash", str(script), *args], env={**env, **overrides},
            text=True, capture_output=True, timeout=15,
        )

    return run, unit, original, calls, backups


def test_candidate_preflight_failure_never_switches(release):
    run, unit, original, calls, backups = release
    result = run("activate", NEW, f"venv-main-{OLD}", "https://example.invalid/mcp", DENY_PREFLIGHT="1")
    assert result.returncode != 0
    assert "fixture candidate permission denied" in result.stderr
    assert unit.read_text() == original
    assert not calls.exists()
    assert not backups.exists()


def test_activation_restart_failure_restores_original(release):
    run, unit, original, calls, backups = release
    result = run("activate", NEW, f"venv-main-{OLD}", "https://example.invalid/mcp", FAIL_RESTART="1")
    assert result.returncode != 0
    assert "rollback: PASS" in result.stderr
    assert unit.read_text() == original
    assert calls.read_text().count("ExecStart=") == 2
    assert (backups / f"rdr-account-gateway.before-main-{NEW}.service").read_text() == original


def test_activation_and_explicit_rollback_preserve_unit_arguments(release):
    run, unit, original, calls, backups = release
    result = run("activate", NEW, f"venv-main-{OLD}", "https://example.invalid/mcp")
    assert result.returncode == 0, result.stderr
    assert unit.read_text() == original.replace(f"venv-main-{OLD}", f"venv-main-{NEW}", 1)
    result = run("rollback", NEW, "https://example.invalid/mcp")
    assert result.returncode == 0, result.stderr
    assert unit.read_text() == original
    assert calls.read_text().count("ExecStart=") == 2
