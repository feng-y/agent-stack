"""Local-service browser sessions that survive a restart without persisting bootstrap links."""
import hashlib
import hmac
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import time

DAY = 24 * 60 * 60
TTL = 30 * DAY  # counted from the last day it was used
TOKEN = re.compile(r"([0-9]{1,12})\.([0-9a-f]{32})\.([0-9a-f]{64})")


def private_directory(path):
    path = Path(path).expanduser().absolute()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.stat()
    if path.is_symlink() or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError("use an owner-only Hoopoe service directory")
    return path


def load_key(start_file):
    parent = private_directory(Path(start_file).expanduser().parent)
    path = parent / (Path(start_file).name + ".session-key")
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=parent) as f:
            f.write(secrets.token_bytes(32))
            f.flush()
            os.fsync(f.fileno())
            try:
                os.link(f.name, path)
            except FileExistsError:
                pass
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("Hoopoe browser session key is not an owner-only file")
        data = handle.read(33)
    if len(data) != 32:
        raise ValueError("invalid Hoopoe browser session key")
    return data


def _signature(key, audience, body):
    return hmac.new(key, (audience + "|" + body).encode(), hashlib.sha256).hexdigest()


def issue(key, audience):
    body = str(int(time.time()) + TTL) + "." + secrets.token_hex(16)
    return body + "." + _signature(key, audience, body)


def valid(key, audience, value):
    m = TOKEN.fullmatch(value)
    if m is None or not time.time() < int(m[1]) <= time.time() + TTL + 1:
        return False
    return hmac.compare_digest(m[3], _signature(key, audience, m[1] + "." + m[2]))


def due(value):
    """Whether a valid session is more than a day old, so using it should extend it."""
    return int(TOKEN.fullmatch(value)[1]) < time.time() + TTL - DAY
