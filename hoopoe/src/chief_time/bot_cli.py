"""Hoopoe's user-facing CLI bridge. BotHost remains the sole Bot execution path."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

# No native, ingress, worker-dispatch or raw export entry from this bridge.
COMMANDS = {"guide", "doctor", "list", "inspect", "install", "inspect-share", "install-share", "readiness", "enable", "set",
            "pause", "ask", "reply", "status"}


def bot_executable():
    candidate = os.environ.get("HOOPOE_BOT_CLI")
    executable = str(Path(candidate).expanduser()) if candidate else shutil.which("agent-stack-bot")
    if executable and os.path.isabs(executable) and os.access(executable, os.X_OK):
        return executable
    return None


def run_bot(args, state: Path):
    args = args or ["guide"]
    if args[0] not in COMMANDS:
        print(json.dumps({"error": "unsupported_bot_command", "commands": sorted(COMMANDS)}), file=sys.stderr)
        return 2
    executable = bot_executable()
    if not executable:
        print(json.dumps({"error": "bot_component_not_installed",
                          "hint": "Install the Bot + SuperAgent components from the matching Agent Stack release or set HOOPOE_BOT_CLI to the installed executable."}), file=sys.stderr)
        return 2
    try:
        return subprocess.run([executable, str(state), *args], check=False).returncode
    except (OSError, ValueError) as error:
        print(json.dumps({"error": "bot_component_unavailable", "detail": str(error)}), file=sys.stderr)
        return 2
