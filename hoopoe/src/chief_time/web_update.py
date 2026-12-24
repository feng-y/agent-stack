"""Update this machine from its own page. The update restarts the service that was asked, so it runs apart from it and leaves its words in a file."""
import os
from pathlib import Path
import re
import subprocess
import time

from . import release_update
from .autostart import KEPT

LOG = ".update.log"
MOST = 6 * 60  # an update that says nothing for longer is gone
_latest = {"at": 0.0, "version": None}


def latest():
    """The newest published version, asked at most every ten minutes; None when it cannot be read."""
    if time.monotonic() - _latest["at"] > 600 or not _latest["at"]:
        try:
            found = release_update.published()["version"]
        except release_update.UpdateError:
            found = None
        _latest.update(at=time.monotonic(), version=found)
    return _latest["version"]


def _log(catalog):
    """(running, text, failed) of the last update started here."""
    path = Path(catalog) / LOG
    try:
        text, age = path.read_text(errors="replace"), time.time() - path.stat().st_mtime
    except OSError:
        return False, "", False
    end = re.search(r"\nexit ([0-9]+)\n$", text)
    if end:
        return False, text[:end.start()].strip()[-1500:], end[1] != "0"
    return age < MOST, text.strip()[-1500:], age >= MOST


def state(catalog):
    running, text, failed = _log(catalog)
    return {"latest": latest(), "running": running, "text": text, "failed": failed}


def start(catalog, version):
    from .web_api import ApiError
    try:
        program = release_update.home() / "current/bin/hoopoe-core"
    except release_update.UpdateError as e:
        raise ApiError(409, "conflict", str(e))
    if _log(catalog)[0]:
        raise ApiError(409, "conflict", "正在更新，请稍等")
    path = Path(catalog) / LOG
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w") as f:
        f.write("正在更新到 " + version + "\n")
    command = ["sh", "-c", 'code=0; "$0" update --yes --version "$1" >>"$2" 2>&1 || code=$?; printf "\\nexit %s\\n" "$code" >>"$2"', str(program), version, str(path)]
    if os.environ.get("HOOPOE_MANAGER") == "systemd":  # it stops everything the service started, whatever its session
        command = ["systemd-run", "--user", "--quiet", "--collect", *(f"--setenv={k}={os.environ[k]}" for k in KEPT if os.environ.get(k)), *command]
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
