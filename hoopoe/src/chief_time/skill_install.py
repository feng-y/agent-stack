"""Install the bundled role contract into native Agent skill directories.

pip owns the package, this explicit command owns only the Chief Time Skill.
No Node.js, Runtime configuration injection, or activation.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from . import __version__
from .resources import skill_path

FILES=("SKILL.md","agents/openai.yaml","references/operations.md","references/todos-chief-prompt-v2.md")
MARKER=".chief-time-install.json"


def digest(value):
    return hashlib.sha256(value).hexdigest()


def atomic_write(path,content):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        tmp=Path(f.name);f.write(content)
    try:
        os.chmod(tmp,0o644)
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def preflight(dst,payload,replace,product):
    if dst.is_symlink() or (dst.exists() and not dst.is_dir()):
        raise ValueError("unmanaged skill path: "+str(dst))
    old={}
    marker=dst/MARKER
    if marker.is_symlink():raise ValueError("unmanaged skill manifest: "+str(marker))
    if marker.exists():
        try:
            m=json.loads(marker.read_text())
            if m["product"]!=product or not isinstance(m["files"],dict):raise ValueError()
            old=m["files"]
        except (ValueError,KeyError,TypeError):raise ValueError("invalid skill installation manifest: "+str(marker))
    # An exact existing native installation can be adopted without a rewrite.
    # Preserve unrelated files and refuse local edits unless expressly replaced.
    for name,body in payload.items():
        p=dst/name
        if any(x.is_symlink() for x in (p,*[q for q in p.parents if q!=dst and q.is_relative_to(dst)])):
            raise ValueError("unmanaged symbolic link in skill: "+str(p))
        if p.exists():
            if not p.is_file():raise ValueError("unmanaged skill resource: "+str(p))
            current=digest(p.read_bytes())
            if current not in (digest(body),old.get(name)) and not replace:
                raise ValueError("local or foreign skill content: "+str(p)+"; use --replace only to replace the selected Skill resources")


def install_skill(home=None,replace=False,*,bot=False):
    product="hoopoe-bot" if bot else "chief-time"
    home=Path(home).expanduser().resolve() if home else Path.home().resolve()
    canonical=home/".agents/skills"/product
    claude_root=Path(os.environ.get("CLAUDE_CONFIG_DIR",str(home/".claude"))).expanduser() if home==Path.home().resolve() else home/".claude"
    claude=claude_root.resolve()/"skills"/product
    payload=({"SKILL.md":(skill_path()/"skills"/product/"SKILL.md").read_bytes()} if bot else
             {name:(skill_path()/name).read_bytes() for name in FILES})
    preflight(canonical,payload,replace,product)
    # Keep the normal native Claude symlink. Also support an existing direct
    # Claude installation without deleting other resources in that directory.
    copy_to_claude=claude.exists() and not claude.is_symlink()
    if claude.is_symlink():
        if claude.resolve()!=canonical.resolve():
            raise ValueError("Claude Skill points to a different owner: "+str(claude))
    elif copy_to_claude:preflight(claude,payload,replace,product)
    manifest={"product":product,"version":__version__,"files":{n:digest(b) for n,b in payload.items()}}
    for dst in [canonical]+([claude] if copy_to_claude else []):
        for name,body in payload.items():
            p=dst/name
            if not p.exists() or p.read_bytes()!=body:atomic_write(p,body)
        atomic_write(dst/MARKER,(json.dumps(manifest,indent=2,sort_keys=True)+"\n").encode())
    if not claude.exists():
        claude.parent.mkdir(parents=True,exist_ok=True)
        claude.symlink_to(os.path.relpath(canonical,claude.parent),target_is_directory=True)
    return {"version":__version__,"codex":str(canonical),"claude-code":str(claude),"activated":False}
