"""Exec a pinned Provider without changing the native agent configuration."""
import argparse
import os
import sys
from .execution_choices import isolated_launch
from .store import Conflict

def main():
    p=argparse.ArgumentParser()
    p.add_argument("catalog");p.add_argument("ref");p.add_argument("--resume")
    p.add_argument("--add-dir")
    p.add_argument("--hoopoe-development-ready",action="store_true")
    p.add_argument("--check-root")
    args=p.parse_args()
    if args.resume and args.hoopoe_development_ready:
        p.error("a resumed session cannot receive a bootstrap prompt")
    try:
        argv,env=isolated_launch(args.catalog,args.ref,args.resume)
        if args.add_dir:
            argv=[*argv,"--add-dir",args.add_dir]
        if args.hoopoe_development_ready:
            from .development_bot import READY_PROMPT, check_prompt
            argv=[*argv,check_prompt(args.check_root) if args.check_root else READY_PROMPT]
        os.execve(argv[0],argv,env)
    except (OSError,Conflict):
        print("Pinned Provider execution unavailable; no native fallback was used.",file=sys.stderr)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
