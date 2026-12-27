"""Run the built-in read-only Codex Chief with this Task's pinned provider and model."""
import os
from pathlib import Path
import sys

from . import execution_choices, runtime_catalog
from .store import Conflict


def supported(pick):
    return pick.get("kind") == "codex" and pick.get("source") in ("magpie","direct","native")


def main(root, args):
    pick = runtime_catalog.select(root, "chief")
    if not supported(pick) or args[:1] != ["exec"]:
        raise Conflict("expected the Task's built-in Codex Chief")
    if pick["source"] in ("magpie","direct"):
        argv, env = execution_choices.isolated_launch(root.parent, pick["ref"])
    else:
        argv, env = pick["argv"], os.environ
    os.execve(argv[0], [*argv, *args], env)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2:])
