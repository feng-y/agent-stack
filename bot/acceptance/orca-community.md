# Third-party Orca Bot acceptance — 2026-12-16

Candidate runtime: `36c5ea7`. Verification through the standalone Bot CLI, using
temporary state directories and synthetic work inputs. No original Orca state,
source repo, connectors, schedules or permissions were changed. No community
plugin, installer, Skill, shell command or author-supplied executable was run.

## Results

- Core Bot suite: **5/5**. Real Codex baseline: **1/1**, three native turns,
  with a separate host process on each command. The pending Wait survived, B
  completed on its new definition, and A resumed on the exact original session and definition.
- [pstack-orca](https://github.com/posaune0423/pstack-orca/tree/807086a07d63d87a13051a4a382e380f6e8b4485/bots):
  `jobs`, `foreman`, `Engineering Lead`, and `benny`. Original
  `template.json` was rejected for all four. The acceptance-only conversion supplies
  identity, folder, Codex adapter and paused state; it does not rewrite publisher
  SOUL.md or MEMORY.md. The CLI install and export preserved those bytes and any
  supported nested memory. A paused fixture rejected input before enable.
  `jobs` ran in real Codex and gave a feature recommendation with a concrete cut.
  `foreman` asked for the shop, crew size and current tracking tool, then resumed
  the same native thread after a CLI restart and gave two actions for the supplied
  spreadsheet and crew. Repeating the same answer produced one continuation. Two
  early runs exposed a too-literal question matcher; the final matcher accepted
  an equivalent natural-language question and the full flow passed.
  Engineering Lead's five Skills and benny's four Skills plus two automations
  were marked for review, not activated; their operational workflows were **not run**.
- [ShotAI Bot Templates](https://github.com/abu-ShotAI/shotai-bot-templates/blob/e6ffa899a01577c4c6b35f2df9429162fe1623bd/src/templates.ts):
  Shot Scout and Roughcut Assembler. The test statically extracts Markdown inputs
  from the publisher's data; it does not execute the generator. Both imported
  text, reported the external tool requirements and the `.mcp.json` file as
  unmigrated, and did not copy the sentinel from the MCP config into any exported
  Bot data. **No ShotAI collection, search, visual QA or export was exercised.**

## Reproduction

Build the CLI first as in [Bot README](../README.md). Fetch the two public source
repos at the exact SHAs above. A checkout is not required; the harnesses read the
pinned objects using Git. Then from Agent Stack:

    python3 bot/acceptance/orca-community.py /path/to/pstack-orca
    node bot/acceptance/shotai-static.mjs /path/to/shotai-bot-templates

The first command uses a signed-in Codex for `jobs` and `foreman` and only performs
static import checks for the other two. The second never launches a model or connects
to a real MCP server.

## Gaps

1. The current importer handles Orca Home and complete Bot records, not community
   template JSON or direct installs from Orca share URLs. Those are distinct paths:
   only the manual template normalization was verified.
2. Preservation of role and memory is not support for Skills, automations, channels,
   or MCP-driven behavior. For a future template importer, import known fields and
   show required dependencies separately; do not represent missing dependencies as runnable.
   This is a functionality/compatibility issue, independent of expanding permissions.
