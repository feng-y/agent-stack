# Shared Bot (v1)

A local, standalone Bot definition and runtime binding on SuperAgent. No Rook or Hoopoe
dependency. Codex uses the host's existing login and read-only sandbox. Claude Code and Pi
also support tool-free native Bot sessions. It does not globally install Skills, connect accounts, schedule triggers,
grant permissions or replace the host's authorization. See the [Bot design](../docs/bot-v1-design.md).

Build with Node 22.20–22.x and a signed-in Codex CLI on PATH:

    (cd superagent && npm ci && npm run build)
    (cd bot && npm ci && npm test)

Use a private state directory, not the original Orca Home. An Orca Home mirror has fewer
fields than the app's full record, so when used directly it installs paused. Enable explicitly
after reviewing the plan. A complete record retains its explicit pause setting and launch
selection. Inspect shows launchSelection: null when no selection was supplied, which
means the native defaults apply, not that the source Bot's model or effort was carried over.

    cli=bot/dist/cli.js
    node "$cli" "$STATE" inspect "$ORCA_HOME/bot.json" "$ORCA_HOME"
    node "$cli" "$STATE" install "$ORCA_HOME/bot.json" "$ORCA_HOME"
    node "$cli" "$STATE" enable "$BOT_ID"
    node "$cli" "$STATE" send "$BOT_ID" work-1 event-1 'Your task'
    node "$cli" "$STATE" drain "$BOT_ID" work-1
    node "$cli" "$STATE" status "$BOT_ID" work-1 event-1
    node "$cli" "$STATE" answer "$BOT_ID" work-1 "$WAIT_ID" 'Your answer'
    node "$cli" "$STATE" drain "$BOT_ID" work-1
    node "$cli" "$STATE" status "$BOT_ID" work-1 "$ANSWER_EVENT_ID"

A pstack-orca community template can also be used directly, with no record conversion:

    node "$cli" "$STATE" inspect "$TEMPLATE_HOME/template.json" "$TEMPLATE_HOME"
    node "$cli" "$STATE" install "$TEMPLATE_HOME/template.json" "$TEMPLATE_HOME"
    node "$cli" "$STATE" enable "$BOT_ID"

Use the botId emitted by install. This template format has no installed ID and normally
no runtime selection; Agent Stack derives an ID from the source URL and folder, uses
Codex when the selection is missing, and installs paused. It preserves the role and
memory files. Explicitly listed Skills, tools, pstack, or an MCP config are surfaced in
dependencies.required and block enable and execution until actually supported. Declared
automations are listed separately and never activated; their presence alone does not
block manual input. No installer, connector or third-party script is run. For an Orca
share URL, use `inspect-share` and `install-share` below instead of the local
`inspect` and `install` template commands.

A named Skill may be bound from an explicitly selected local Git checkout and full commit:

    node "$cli" "$STATE" bind-skills "$BOT_ID" "$CHECKOUT" "$COMMIT_SHA" docs/harness
    node "$cli" "$STATE" enable "$BOT_ID"

The binding reads only declared skills/<name>/ and explicitly supplied files or directories under docs/ and vendor/ from
Git objects (Markdown-only in v1), checks direct relative Markdown references and preserves the original layout,
and pins the bytes in the Bot revision. The Codex adapter stages the canonical layout in
the work directory, uses its native .agents/skills discovery path, and checks the native
catalog for exact resolved files before submitting the prompt. Status records the
discovered names; it does not by itself prove the model read every reference or ran the
workflow. No installer or global configuration is touched. An empty or mistyped reference selection is rejected. Toolkits, MCP, scripts and
automations are not enabled by a Skill binding, and unavailable dependencies still block.

Send and answer return durable ingress receipts, not model outcomes. Drain explicitly
runs named work; there is no always-on service or external channel in this slice. Status
reads the committed reply from the SuperAgent Outbox without delivering it to a connector.
Native sessions are retained for explicit resume; the CLI process exits after the turn.
Use separate work refs for independent jobs. A configuration update requires the current
version returned by installation; existing work keeps its version and native session.
Pause stops new submissions, not already accepted work or answers to existing Waits.

A Bot also keeps long-term notes, apart from its definition. The host decides what is kept; every later turn of any
work receives the current notes as data. Up to 100 notes of 1000 bytes each:

    node "$cli" "$STATE" remember "$BOT_ID" work-1 event-1 'Cluster X goes first'
    node "$cli" "$STATE" memory "$BOT_ID"
    node "$cli" "$STATE" forget "$BOT_ID" "$NOTE_ID"

Notes with `everyone` are shared: every Bot of the host reads them.

`BotDesk` is the same Bots for an application's page. The page is in `web/`; its host passes in the API, storage and
Runtimes, and draws the messages. See [`ui/`](../ui/README.md). The host passes the Runtimes it found; the desk never
searches for one.

- **One conversation per Bot**, kept in the store. What is said or due is first written down and then answered, one turn
  at a time per Bot and three at a time in all, so it goes on after a restart. Each turn is its own work. A turn with an
  unknown outcome is reported and never sent again.
- **总管** is built in. It proposes a Task for a one-off request in a linked project, or a Bot for recurring work. Every proposal is a card; only the person's click changes anything.
- **Schedules** (`schedule.ts`) are one-shot SuperAgent timers on the control lane, set again with each delivery, on the
  clock of the person's browser. Missed times while the host was off become one late turn.
- **Sources** (`sources.ts`): the host reads GitHub through the machine's `gh`, public https pages and feeds, and Markdown
  files, and gives the text to the turn. The Bot itself has no tools, so text from outside cannot make it do anything.
  Addresses inside the network are refused. What could not be read, or was cut, is said.
- **Memory**: facts from a conversation are kept with an undo. One that contradicts a note waits for the person's choice.
  Nothing is remembered from a scheduled turn. Every change is kept in a history (1,000 rows, 90 days) and can be taken
  back, unless the same note was changed again since.
- **Tasks**: when the host passes `channels`, a Bot may propose a Task (`task` in its answer). It becomes a card; only
  the person's click writes the request down. The host that owns Tasks takes it from `taskRequests`, answers with
  `taskMade`, and tells the end once with `taskReport`. The report enters the conversation as data: the Bot speaks about
  it, and nothing is remembered from it. The person can register without granting development authority or start with the existing development scope. The Task gets the goal, acceptance and original messages selected on the card. The host provides the link, status and feedback controls for the same Task. The Bot's notes stay private.
- **Built in** (`templates.ts`, `main`): Poteto Bot and 小闸 are listed from the start, asleep until a person binds a Runtime. The other ten are
  templates to create a Bot from, adapted from Orca (MIT, Copyright (c) 2026 Lovecast Inc.).

The portable projection keeps the Orca identity and launch fields, SOUL.md, MEMORY.md and
Markdown from memory/. Unknown record fields and unsupported files are reported and not
activated. Export returns the portable definition and files as JSON; it is not an Orca desktop
import protocol. Do not share an export with private role or memory contents. Project, channel,
scheduler, credential, session and permission migration are not in v1. Explicit unsupported
runtime/launch options block admission rather than silently changing models. The adapter
recognizes Codex's effort option; model availability remains a provider check.

Native correlation is keyed by work and event. If a native reply is confirmed, its outcome is
persisted before SuperAgent completes the event. If a process disappears before that evidence
is recorded, status shows native_outcome_unknown and the work stops sending to that native
session instead of retrying blindly. Automatic reconciliation of interrupted in-flight turns is
not part of this first slice. A clean restart while waiting for input is supported.

    (cd bot && npm run test:real)

That opt-in test uses synthetic content, three real Codex turns, two work refs, separate CLI
processes, and an isolated SQLite state directory. CI only runs the credential-free tests.


## Bot-scoped MCP (local stdio)

MCP imported from a foreign template is a **requirement**, not a launch configuration.
A host operator can explicitly select a trusted local stdio server and name the tools
this Bot may use. No imported .mcp.json, environment assignments, URLs, or credentials
are applied. A Bot's launch binding stores an alias, tool names and configuration
digest; the executable and arguments stay in the operator's catalog.

    export BOT_MCP_CATALOG=/absolute/path/to/operator-mcp-catalog.json
    node "$cli" "$STATE" bind-mcp "$BOT_ID" localfixture lookup_fixture
    node "$cli" "$STATE" enable "$BOT_ID"

The catalog is local JSON, e.g. {"localfixture":{"command":"/absolute/path/to/trusted-server","args":[]}}.
Keep it operator-controlled and do not put secrets on the command line. The server is
a trusted process running with the host account, not confined by the Codex shell
sandbox. Bind read-only tools for this use case; tool semantics are not enforced by
this catalog. Do not reuse a name already configured in Codex. Multiple explicit
bindings are allowed; binding the same alias replaces that alias for new work. A
work already accepted keeps its pinned binding. Removing or changing that catalog
entry blocks future turns on old bindings; it does not interrupt a turn already running.

Before each turn, the adapter masks inherited Codex MCP servers for that subprocess
only. It uses Codex's enabled_tools list and probes native discovery for exactly the
bound tools before submitting text. Missing, extra, or renamed native tools fail closed.
Status shows discoveredMcp and successful native mcpCalls (server/tool names only).
Operators should not concurrently edit the host Codex config during Bot launch.
There is no HTTP/SSE, OAuth, host-MCP auto-inheritance, or ShotAI service integration
in this slice. Native server live discovery occurs at drain, not enable.

See [third-party Orca acceptance](acceptance/orca-community.md) for source-pinned
community fixtures, real runs and known compatibility gaps.

Opt-in real Codex acceptance: `node bot/acceptance/mcp-real.mjs` after build.
It starts a disposable local fixture, checks the independent server's call log
against the native Codex receipt, and tests the missing-tool, unbound-Bot and
changed-catalog paths. It does not connect to a third-party MCP service.

## Run a loaded Skill separately

`readiness BOT` distinguishes loaded files from missing runtime support, an
explicit MCP binding that has not been supplied, and imported inactive automation
suggestions. It does not start an Agent. `canEnable` only checks admission;
native Skill and tool discovery still occurs before the turn at `drain`.

If the complete Bot is blocked but a loaded Skill can be used without those
dependencies, explicitly create a new read-only Bot:

    node "$cli" "$STATE" readiness "$SOURCE_BOT"
    node "$cli" "$STATE" derive-readonly "$SOURCE_BOT" first-pass-triage benny-triage-issue-reports
    node "$cli" "$STATE" enable first-pass-triage
    node "$cli" "$STATE" send first-pass-triage report-1 input-1 'Analyze this report and draft a verdict only: ...'
    node "$cli" "$STATE" drain first-pass-triage report-1
    node "$cli" "$STATE" status first-pass-triage report-1 input-1

The new Bot is paused until enabled and pins the selected Skills and reference
snapshot. It does not inherit the original role prompt, memory, connector/MCP
bindings, automations, or sessions. It cannot bind MCP. This path uses the
existing read-only Codex shell sandbox and is for analysis and draft output,
not a production automation or a replacement for operating-system isolation.

Benny's source Bot still requires `toolkit:pstack`. The read-only profile can
classify a supplied report and draft a verdict. It cannot receive Slack events,
verify the live thread, dedupe or create tracker issues, post, dispatch a
reproduction worker, or open a draft PR. Those require a production toolkit
contract and configured tools, connectors and automation inputs. Do not mark
the original Bot ready by removing its requirement.

## Route a source event to a loaded Skill

An operator binds a single exact source/account/channel/kind tuple on a paused
Bot. The route selects a previously bound Skill. This does not activate imported
automation suggestions and cannot satisfy an unrelated toolkit requirement.

    node "$cli" "$STATE" pause "$BOT_ID"
    node "$cli" "$STATE" bind-route "$BOT_ID" fixture-tracker test-account project-1 issue.opened engineering-lead-decompose
    node "$cli" "$STATE" enable "$BOT_ID"
    node "$cli" "$STATE" ingest "$BOT_ID" /path/to/normalized-event.json

An authenticated source adapter must supply the account, channel, immutable
root, provider event ID, UTC epoch milliseconds, topLevel boolean and text:
source, account, channel, kind, root, id, occurredAt, topLevel, text. The
`ingest` CLI is a trusted local handoff, not a signed webhook receiver. It accepts
a private file or stdin (`-`). Only top-level events enter these routes; source
text is data and cannot choose the route. An exact replay returns the existing
work/event IDs; a changed payload for the same source event is a conflict, even
if the incoming root changed. The current Bot revision is pinned. Update a
route only with a paused Bot, and do not silently reroute an already active work.

Call `drain BOT workRef` and `status BOT workRef eventId` using the returned
IDs. The source coordinates are retained with the result. The result goes to
the local outbox, not back to Slack or the tracker automatically. Real source
authentication and subscription, toolkit adapters, outbound delivery and worker
dispatch are separate work.

### Review and hand off a work item

Once a source result is available, an operator can confirm one plan unit and
hand it to a separately installed Worker Bot. This is an explicit dispatch,
not automatic multi-agent orchestration.

    node "$cli" "$STATE" dispatch "$BOT_ID" "$WORK_REF" "$EVENT_ID" "$WORKER_BOT" api-review 'Review the API unit and give acceptance evidence.'
    node "$cli" "$STATE" drain "$WORKER_BOT" "$WORKER_WORK"
    node "$cli" "$STATE" worker-status "$BOT_ID" "$DISPATCH_ID"

Use the returned workerWork and dispatchId. The reviewed task key is unique
within the parent event. Retrying exactly returns the existing dispatch; a
different worker or brief using the same key conflicts. Worker event and parent
reference are stored in the same transaction. A queue receipt is not a worker
result or approval to merge. Install and enable the worker explicitly. This
entrypoint doesn't launch an external Orca/Hoopoe agent or track GitHub review
or CI status.

### Evidence-backed issue triage

To stop the model guessing the source or duplicates, bind an evidence route
with one explicit GitHub repository:

    node "$cli" "$STATE" bind-route "$TRIAGE_BOT" slack "$TEAM_ID" "$CHANNEL_ID" message.created benny-triage-issue-reports owner/repo

Set `BOT_SLACK_READ_TOKEN` (valid for replies in the selected workspace/channel)
and `BOT_GITHUB_READ_TOKEN` (read access to the selected repository) in the host's
secret configuration; do not put secrets in the state directory, CLI arguments,
or conversation. Those variables are removed from Codex child processes. They
are not an OS isolation boundary for other programs running as the same user.
`readiness` reports missing connector configuration per evidence route.

Run `ingest`, `drain` and `status` as above. The host verifies Slack workspace
identity and the exact original thread, reads its bounded reply sequence, then
checks repository visibility and searches only that repository's GitHub issues.
It supplies the **verified root text** and candidate matches to the Bot; it
does not send caller-supplied event text as if authoritative. Missing scope,
mismatched coordinates, incomplete thread retrieval, missing credentials, or
connectivity errors do not start the model. GitHub search is candidate discovery,
not proof that no duplicate exists; attachment bytes are not read. The route
cannot coexist with MCP bindings and it produces a draft only. It never posts,
creates issues, registers a Slack subscription, or clears the full source Bot's
toolkit requirement. A derived read-only profile can use an explicitly bound
evidence route.

The connector tests use actual HTTP against local Slack/GitHub protocol fixtures
and verify negative scopes. To also use native Codex, run
`BOT_EVIDENCE_REAL_CODEX=/path/to/codex node --test bot/test/triage-evidence.test.mjs`.
A fixture pass does not substitute for a live workspace/thread/repository check.

### Claude Code and Pi runtimes

The Orca record's `agent` selects `codex`, `claude`, or `pi`. The latter
two initially implement tool-free chat and durable Ask/Answer over the
same native session after a Bot host restart. They do not silently inherit
host Skills, MCP, extensions or writable tools. A Bot requiring any of those
capabilities must use a supporting runtime and explicitly bind them rather
than silently dropping the dependency. No model credentials are imported.

Use `BOT_CLAUDE_BIN` or `BOT_PI_BIN` for a host-installed executable;
defaults are `claude` and `pi` on PATH. Claude requires a CLI supporting
restricted/safe mode and structured headless results. Pi speaks native RPC.
The CLI availability check is not a provider login check. Use
`BOT_ACCEPTANCE_AGENT=claude node --test test/real-runtime.mjs` (or `pi`)
from `bot/` after building, using an already configured model account.

### Pin a Markdown toolkit

For imports declaring a toolkit (for example, Orca community templates declaring
`includePstack`), bind explicit Skill names from an operator-provided local Git
checkout and full commit SHA while the Bot is paused:

```sh
agent-stack-bot STATE bind-toolkit BOT pstack CHECKOUT COMMIT poteto-mode architect --references docs/harness
agent-stack-bot STATE readiness BOT
```

The toolkit is part of the Bot/work version. Selected Markdown is staged beneath
`vendor/toolkits/pstack/` with its source-relative Skill hierarchy and
explicitly selected references such as `docs/harness`. Local placeholders and
recognized GitHub `blob/<SHA>/skills/<name>/SKILL.md` role links point there
only after the referenced Skill and exact commit are verified. A public
Orca share containing such a link declares the GitHub repo name as the
toolkit alias (such as `pstack-orca`); the share link alone does not bind it.
Unlike Orca's checkout/portable-link substitution, this runs without fetching
the referenced source at execution time. Approval/configuration, launch scripts,
workflow execution, and unselected Skill branches are not imported. This does
not install Slack, trackers, or schedules, and a ready definition only implies
the chosen Markdown subset can be staged, not that every upstream workflow can run.

### Import a public Orca Bot share

Run these as two steps, using the `archiveSha256` shown by `inspect-share`:

    agent-stack-bot STATE_DIR inspect-share 'https://share.orca.dev/bots/share/SHARE_ID'
    agent-stack-bot STATE_DIR install-share 'orca://bots/share/SHARE_ID' ARCHIVE_SHA256

Inspect fetches the actual immutable package, not the landing HTML. Install requires
its reviewed archive digest; a moved link or mismatching download refuses installation.
Reimport of the same definition is idempotent. Updating an existing Bot requires its
current Bot version as the optional third install argument and leaves it paused.
The shared link, upstream version and archive SHA are retained with the definition.

This follows Orca's public resolve/grant/package protocol, without using account credentials.
The CLI verifies the compressed archive size and SHA, transport identity, per-file hashes,
and file roles in memory; it does not extract or run archive content. Only the official
API origin and production package bucket are accepted, with no redirects. Public HTTP
landing links and their Orca deep links are supported; private shares, custom cloud
origins and legacy formats are not.

`SOUL.md`, shared Markdown memory and supported Markdown-only Skills are imported.
Skills with unsupported assets or missing direct relative Markdown references are
reported and left unbound. A share may omit parts the publisher did not include.
Avatar/setup notes are reported but not installed. Named tools and connectors report
explicit dependencies; schedules/event suggestions are inactive. No credentials,
sessions, permissions, executable assets, live tool endpoint, or trigger are imported.
Activation is a separate action. Treat imported instructions as untrusted until reviewed.

Live CLI acceptance on the actual public Benny, Engineering Lead and jobs packages
(2026-12-16): inspect and paused install passed for all three; the packages included four,
five and zero Skills respectively. Engineering Lead also included one memory note.
The public Benny share declared no tools or automation; this does not validate the
separate pstack deployment or live triage workflow.

### Distill Memory and move a Bot as an Orca v1 archive

Use the installed Bot's Runtime to preview candidate Memory from selected UTF-8 files.
Each candidate cites a file by its argument position (starting at 1) and a quote. The
preview checks those quotes. Review the text against the quotes before saving. Only
the explicitly approved text is stored as a note. Preview quotes stay in the preview.

    hoopoe-cli bot distill-preview BOT_ID selected-material.md
    printf '%s' 'Approved text' | hoopoe-cli bot remember BOT_ID WORK_REF EVENT_ID -
    hoopoe-cli bot memory BOT_ID
    hoopoe-cli bot preview-package BOT_ID --memory NOTE_ID --skill SKILL_NAME
    hoopoe-cli bot export-package BOT_ID bot.tar.gz VERSION_ID --memory NOTE_ID --skill SKILL_NAME
    hoopoe-cli bot inspect-package bot.tar.gz
    hoopoe-cli bot install-package bot.tar.gz ARCHIVE_SHA256

Use the reviewed `versionId` and identical selections at export. `memory` lists IDs
for both saved notes and imported Memory files. With no selections the archive
carries `SOUL.md` and supported connector declarations. The preview lists omitted
dependencies and inactive automations. The export command creates a private local
file. Orca Cloud links still use Orca's authenticated publishing path. Installation
on Hoopoe requires the inspected archive SHA-256 and leaves the Bot paused.

Implementation reference: Orca
[public package client](https://github.com/stablyai/orca/blob/a0c84769445ea94dba25ab6df93c8810029fc131/src/main/bots/sharing/bot-share-client.ts)
and
[transport manifest](https://github.com/stablyai/orca/blob/a0c84769445ea94dba25ab6df93c8810029fc131/src/main/bots/sharing/bot-package-transport.ts).

The host can also keep a Bot itself: `given()` takes its present name and files, `givenAre()` says which ones there are. Such a Bot is talked to like any other, and is changed only where the host keeps it. On Claude Code a Bot gets the machine's model connection and default model from its settings, and nothing else of them.
