"""Hoopoe's user-facing CLI bridge. BotHost remains the sole Bot execution path."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

# No native, ingress, worker-dispatch or raw export entry from this bridge.
COMMANDS = {"guide", "doctor", "list", "inspect-share", "install-share", "readiness", "enable",
            "pause", "ask", "reply", "status", "memory", "remember", "distill-preview", "preview-package", "export-package",
            "inspect-package", "install-package"}


def executable():
    candidate = os.environ.get("HOOPOE_BOT_CLI")
    found = str(Path(candidate).expanduser()) if candidate else shutil.which("agent-stack-bot")
    return found if found and os.path.isabs(found) and os.access(found, os.X_OK) else None


def run_bot(args, state: Path):
    args = args or ["guide"]
    if args[0] not in COMMANDS:
        print(json.dumps({"error": "unsupported_bot_command", "commands": sorted(COMMANDS)}), file=sys.stderr)
        return 2
    program = executable()
    if not program:
        print(json.dumps({"error": "bot_component_not_installed",
                          "hint": "Install the Bot + SuperAgent components from the matching Agent Stack release or set HOOPOE_BOT_CLI to the installed executable."}), file=sys.stderr)
        return 2
    try:
        return subprocess.run([program, str(state), *args], check=False).returncode
    except (OSError, ValueError) as error:
        print(json.dumps({"error": "bot_component_unavailable", "detail": str(error)}), file=sys.stderr)
        return 2
