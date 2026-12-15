#!/usr/bin/env python3
"""Run the mechanical RDR contract lint. Usage: python scripts/lint_contract.py"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rdr.contract_lint import main  # noqa: E402

raise SystemExit(main(ROOT))
