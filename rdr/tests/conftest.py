"""build.sh sets RDR_EXPECT_INSTALLED=1: then the suite must run against the installed wheel."""

import os
import sys
from pathlib import Path

import rdr

if os.environ.get("RDR_EXPECT_INSTALLED") == "1":
    package = Path(rdr.__file__).resolve()
    prefix = Path(sys.prefix).resolve()
    if prefix not in package.parents or "site-packages" not in package.parts:
        raise SystemExit(f"rdr imported from {package}, not from the venv under test ({prefix})")
