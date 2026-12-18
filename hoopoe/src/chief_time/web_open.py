"""Open the authenticated local workbench from the owner-only startup file."""
from pathlib import Path
import os
import re
import stat
import webbrowser

URL = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}/#cap=[-A-Za-z0-9_]{43}")


def open_local(file=None):
    if file is None:
        home = Path.home()
        candidates = ([Path(os.environ["HOOPOE_START_FILE"])] if os.environ.get("HOOPOE_START_FILE") else
                      [home/".local/share/hoopoe/run/start.url", home/".local/state/hoopoe/run/start.url"])
        file = next((p for p in candidates if p.is_file()), None)
    if file is None:
        raise ValueError("no Hoopoe startup link; start the installed Core first")
    with os.fdopen(os.open(Path(file).expanduser(), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding="ascii") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
            raise ValueError("invalid private Hoopoe startup file")
        link=f.read(256).strip()
    if not URL.fullmatch(link):
        raise ValueError("invalid local Hoopoe startup link")
    if not webbrowser.open(link):
        raise ValueError("no local browser could be opened")
    return 0
