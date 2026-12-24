# Third-party Orca Bot acceptance — 2026-12-16

Original baseline runtime: `36c5ea7`. Verification through the standalone Bot CLI, using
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

## Direct importer and dependency gate recheck

The current harness tests the original pstack-orca template.json files directly:
install and export check source role/memory bytes and a stable Bot ID. Jobs and
Foreman run through the real Codex adapter. Engineering Lead and benny must remain
paused and fail enable with the named missing Skills; benny's two automations are
present in the inactive list. Both ShotAI static samples must fail enable with their
missing tools and MCP config; no credentials or connector settings are copied.

## Reproduction

Build the CLI first as in [Bot README](../README.md). Fetch the two public source
repos at the exact SHAs above. A checkout is not required; the harnesses read the
pinned objects using Git. Then from Agent Stack:

    python3 bot/acceptance/orca-community.py /path/to/pstack-orca
    node bot/acceptance/shotai-static.mjs /path/to/shotai-bot-templates

The first command uses a signed-in Codex for `jobs` and `foreman` and only performs
static import checks for the other two. The second never launches a model or connects
to a real MCP server.

## Remaining gaps

1. Direct import is now supported for the local pstack-orca community format, but
   Orca public share URL installation and other publishers' proprietary template
   generators are distinct and not supported by the importer.
2. The gate reports and blocks missing dependencies; it does not install Skills,
   turn on automations, connect MCP providers or migrate channel permissions.
   The ShotAI cases still use static source extraction and never touch a live library.

## Native Skill binding follow-up

- Source: the same pinned pstack-orca commit above. Real Engineering Lead imported
  unmodified with its five declared Skills. Before binding, enable failed; binding
  without the reference directory failed on the relative runtime.md link.
- With the selected commit and docs/harness bound, Codex's native catalog reported
  all five exact files. In the read-only run on lemon_hnsw, independently captured
  Codex command receipts showed successful reads of the decompose Skill, runtime.md
  and codex.md. The reply produced the separate API/UI plan, the Skill's completion
  rule, and the referenced Codex fallback. No worktree, worker, PR or scheduler was
  created by the Bot. The same input on a Linux host proved discovery only: bwrap
  blocked the reads, and we did not relax the sandbox.
- Reproduce on a host that can run read-only shell commands in Codex:
  `node bot/acceptance/engineering-lead.mjs /path/to/pstack-orca /path/to/codex`.
  The script uses a temporary checkout projection and saves the test turn's native
  stdout only long enough to verify the command outputs.
- This closes the tested Skill binding/discovery/read path, not every Engineering
  Lead workflow. ShotAI's MCP and automatic execution of third-party workflow
  side effects remain out of scope.

## Repository-relative references

The original Benny template is a regression fixture for Bot loading. An explicit
Markdown file or directory under `docs/` or `vendor/` can be selected from the
same pinned commit as the Skill. The loader preserves the path and bytes; it
does not fetch references at runtime or silently enable the pstack toolkit.
Missing selections, symlinks, non-Markdown files, and direct missing Skill links
fail at binding. For Benny the 4 Skills now bind; the unmodified template remains
paused until its `toolkit:pstack` dependency is explicitly bound. The original
Bot then reads the pinned pstack methodology locally; two automations remain inactive.

Run `node bot/acceptance/benny-references.mjs PSTACK_REPO [CODEX_BINARY]` after
building. Without a binary it checks the imported template and exact reference
bytes only. With a binary it also uses the public derive-readonly command to run a separate Bot using
Benny's triage rubric and synthetic input. Neither starts the original automation
or uses Slack, a tracker, or a reproduction worker.

## Source routing and worker handoff

`engineering-lead.mjs` uses a normalized tracker fixture event and the
original community Engineering Lead definition. It exercises per-source routing
and duplicate admission with native Codex, then explicitly hands one reviewed
unit to a separately installed Codex Worker and queries the durable result.
The tracker fixture is not a live webhook. The operator confirms the unit; the
Bot does not autonomously launch external workers, check CI or merge code.

For the original Benny, binding a triage event route does not clear its
`toolkit:pstack` blocker. The live source-thread reader and tracker query still need configured read-only
credentials and a sample. Mutations, outbound replies and imported automations remain inactive.

## Engineering Lead: manual PR follow-up

Use `node bot/acceptance/github-pr-followup.mjs OWNER/REPO PR EVENT_PATH` to
collect public read-only PR facts through GitHub CLI. Save its stdout separately
as FACTS_JSON. The collector rechecks head SHA after check-run and review
reads, records coverage, and does not infer required checks, review policy,
worker state or mergeability. To run the original Bot with the live evidence:

    node bot/acceptance/engineering-lead-followup.mjs PSTACK_CHECKOUT CODEX_BINARY EVENT_PATH FACTS_JSON

An unchanged snapshot retains the same event ID and is processed once, not
once per poll. Unit tests use a controlled failing check for fingerprint,
coverage and stale-head cases; the live PR observation need not have a failure.
There is no scheduler, review request, CI rerun, peer dispatch or merge here.
