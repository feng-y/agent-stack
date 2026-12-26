"""Update this machine from its own page. The update restarts the service that was asked, so it runs apart from it and leaves its words in a file."""
import os
from pathlib import Path
import subprocess
import time

from . import release_update
from .autostart import KEPT

LOG = release_update.LOG
_latest = {"at": 0.0, "version": None}


def latest(*, refresh=False):
    """The newest published version, asked at most every ten minutes; None when it cannot be read."""
    started = time.monotonic()
    if refresh or started - _latest["at"] > 600 or not _latest["at"]:
        try:
            release = release_update.published(refresh=refresh)
            found = release["version"]
        except release_update.UpdateError:
            found = None
        if started >= _latest["at"]:
            _latest.update(at=started, version=found)
    return _latest["version"]


def _log(catalog):
    try:
        owner = release_update.updating(release_update.home())
    except release_update.UpdateError:  # source checkout
        owner = None
    return release_update.log_status(catalog, owner)


def state(catalog, *, refresh=False):
    version = latest(refresh=refresh)
    running, text, failed = _log(catalog)
    return {"latest": version, "running": running, "text": text, "failed": failed}


def start(catalog, version):
    from .web_api import ApiError
    try:
        root = release_update.home()
    except release_update.UpdateError as e:
        raise ApiError(409, "conflict", str(e))
    path = Path(catalog) / LOG
    with release_update.update_log(catalog) as f:
        if _log(catalog)[0]:
            return
        f.truncate(0)
        f.write(f"正在更新到 {version}，开始于 {time.strftime('%Y-%m-%d %H:%M:%S %Z')}\n")
        f.flush()
        try:
            _launch(root / "current/bin/hoopoe-core", version, path)
        except OSError as exc:
            f.write(f"启动更新失败：{exc}\nexit 1\n")


def _launch(program, version, path):
    command = ["sh", "-c", 'export HOOPOE_WEB_UPDATE=1; code=0; "$0" update --yes --version "$1" >>"$2" 2>&1 || code=$?; printf "\\nexit %s\\n" "$code" >>"$2"', str(program), version, str(path)]
    if os.environ.get("HOOPOE_MANAGER") == "systemd":  # it stops everything the service started, whatever its session
        command = ["systemd-run", "--user", "--quiet", "--collect", *(f"--setenv={k}={os.environ[k]}" for k in KEPT if os.environ.get(k)), *command]
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
