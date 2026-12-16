"""Exec a pinned Magpie preset without changing the native agent configuration."""
import argparse
import os
import sys
from .execution_choices import isolated_launch
from .store import Conflict

def main():
    p=argparse.ArgumentParser()
    p.add_argument("catalog");p.add_argument("ref");p.add_argument("--resume")
    args=p.parse_args()
    try:
        argv,env=isolated_launch(args.catalog,args.ref,args.resume)
        os.execve(argv[0],argv,env)
    except (OSError,Conflict):
        print("Pinned Magpie execution unavailable; no native fallback was used.",file=sys.stderr)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
