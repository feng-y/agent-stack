---
name: hoopoe-bot
description: Use Hoopoe to find, import, and converse with its configured Bots from Codex or Claude Code. Use when the user explicitly asks to use a named Hoopoe Bot or import an Orca Bot share.
disable-model-invocation: true
compatibility: Requires the installed hoopoe-cli and matching Agent Stack Bot component.
---

# Hoopoe Bot

Run `hoopoe-cli bot guide` first and follow that installed command guide. Use
the same executable throughout. If it or the Bot component is unavailable, show
the installation error and stop. Do not download code, write runtime settings,
or substitute another executable inside the session.

Use the Bot selected by the user. Present the Bot's result or its question in
this conversation; the user does not have to switch to a different window.
This is a conversation with a Bot, not approval to dispatch a Goal, change a
Rook record, or merge anything.

If the CLI reports `bot_codex_requires_host_execution:...`, the caller's
sandbox cannot start this runtime. The new message or answer was not accepted.
Use the TUI's ordinary, explicit user approval for only the same
`hoopoe-cli bot ask` or `reply` command, retaining its work and request IDs.
If that approval is unavailable or declined, stop and explain. Never change
the sandbox, move credentials, or blindly retry an unknown outcome.

If a public Orca share command reports `bot_share_requires_host_execution:...`,
use a one-command approval for that exact inspection. Install only after the
user confirms the preview, using its exact archive digest. Do not add a
persistent permission rule.
