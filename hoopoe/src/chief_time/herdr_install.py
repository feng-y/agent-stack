"""Install only the Chief Time Mod from installed package resources."""
from pathlib import Path
import json
import os
import shutil
import sysconfig
import tempfile

def atomic_write(path,data,mode):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(data);temp=Path(f.name)
    try:os.chmod(temp,mode);os.replace(temp,path)
    finally:temp.unlink(missing_ok=True)

def install_herdr(machine="",remote_cli=None,profile_root=None,app_home="~/.config/herdr-app",update=False):
    if machine and not remote_cli:raise ValueError("--machine requires --remote-cli on the Chief host")
    cli=remote_cli or str(Path(sysconfig.get_path("scripts"))/"chief-time")
    if not Path(cli).is_absolute():raise ValueError("use the installed CLI's absolute path")
    if not machine and not Path(cli).is_file():raise ValueError("local Chief Time console entry not found")
    src=Path(__file__).resolve().parent/"herdr"
    dst=Path(app_home).expanduser().resolve()/"mods/chief-time"
    if dst.exists():
        if not update:raise ValueError("Chief Time mod exists; use --update")
        if not (dst/"main.js").is_file() or not (dst/"mod.json").is_file() or "Chief Time" not in (dst/"main.js").read_text():
            raise ValueError("foreign mod directory")
    dst.mkdir(parents=True,exist_ok=True)
    for name in ("main.js","mod.json"):atomic_write(dst/name,(src/name).read_bytes(),0o644)
    config={"machine":machine,"cli":cli,"root":profile_root or ""}
    atomic_write(dst/"config.js",("export default "+json.dumps(config,ensure_ascii=False)+";\n").encode(),0o600)
    return {"mod":str(dst),"config":config,"activated":False}
