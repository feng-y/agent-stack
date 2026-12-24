"""Open the authenticated local workbench from the owner-only startup file."""
from pathlib import Path
import os
import re
import stat
import webbrowser

from .service import _start_file, answers

URL = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/#cap=[-A-Za-z0-9_]{43}")


def open_local(file=None):
    if file is None:
        file = _start_file()
        old = Path.home() / ".local/share/hoopoe/run/start.url"  # where earlier installs kept it; may be left over
        if not file.is_file() and not os.environ.get("HOOPOE_START_FILE") and old.is_file():
            file = old
        if not file.is_file():
            raise ValueError("Hoopoe 没有在运行。先执行 hoopoe-core start")
    with os.fdopen(os.open(Path(file).expanduser(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="ascii") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
            raise ValueError("invalid private Hoopoe startup file")
        link=f.read(256).strip()
    if not URL.fullmatch(link):
        raise ValueError("invalid local Hoopoe startup link")
    address = link.split("#")[0]
    if not answers(address):
        raise ValueError(f"Hoopoe 没有在运行（{address}）。先执行 hoopoe-core start")
    if not webbrowser.open(link):
        raise ValueError("no local browser could be opened")
    print(f"已打开。以后在这个浏览器里直接访问 {address}")
    return 0
