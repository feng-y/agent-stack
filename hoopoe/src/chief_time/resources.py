"""Resolve the single canonical Skill and immutable wheel resources."""
from pathlib import Path

def skill_path():
    package=Path(__file__).resolve().parent
    for candidate in (package/"skill",package.parents[1]):
        if (candidate/"SKILL.md").is_file() and (candidate/"references/operations.md").is_file():
            return candidate
    raise RuntimeError("Chief Time Skill resources are missing")
