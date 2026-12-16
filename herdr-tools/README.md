# Herdr Tools

Agent-facing, low-change infrastructure shared by RDR and Hoopoe. One TypeScript implementation, Node 22, no runtime npm dependencies, no Flockbook runtime, no model, no database or service.

## Build and joint release

Build once from the Agent Stack release commit used by Hoopoe and distributed alongside the pinned RDR wheel:

    bash herdr-tools/build-release.sh

The command produces the package and `manifest.json` in `herdr-tools/release/`. Use this build in the coordinated RDR/Hoopoe release pipeline; distribute the existing tarball instead of recompiling it on each device.

The package tarball includes compiled JavaScript, declarations, and the CLI entry point. Install the **same tarball** into Hoopoe's Node package environment and on each Agent host that RDR/HC accesses:

    npm install /absolute/path/to/feng-y-herdr-tools-0.1.0.tgz
    npm install --global --prefix "$HOME/.local" /absolute/path/to/feng-y-herdr-tools-0.1.0.tgz

The first command is for the Hoopoe TS project; the second is for the OS user owning HC. Ensure Node 22 and the install prefix's bin directory are on PATH. RDR remains Python and only invokes the installed CLI via its existing device exec. CI produces the tarball, checksums and source commit; do not independently build or version a Python helper. Build provenance is the Git release commit + tarball digest.

## Local TypeScript API

    import { HerdrClient } from '@feng-y/herdr-tools';

    const client = new HerdrClient();
    const agents = await client.listAgents();
    const reader = client.readOnly();
    const snapshot = await reader.inspect('t123');
    // For a resolved snapshot, pass its cursor to the next inspect.
    // The Viewer gets only reader, never send or HC input.

The target Hoopoe TypeScript Core imports this API directly. The legacy Python backend in the current repository uses the same CLI for its read-only Viewer and survey until the TS migration lands. No second native parser is needed for this observation surface. Existing Chief final-reply attribution, durable action claims, logical membership and authorization semantics remain authoritative; they must not be replaced with lossy observation windows.

## CLI (same implementation, remote boundary)

    herdr-tools doctor
    herdr-tools list
    herdr-tools list --local
    herdr-tools inspect t123 --limit 80
    herdr-tools inspect t123 --cursor '<cursor JSON>'
    herdr-tools send t123 --binding '<native.binding>' --message '...'
    herdr-tools send t123 --binding '<native.binding>' --message '...' --queue

JSON protocol v1: {protocol, ok, result | error}. List normalizes HC ls/get shapes, includes unmanaged Agents and reports partial discovery. Inspect returns bounded events, cursor, reset/history_truncated/more, native identity and observational facts. Unresolved/ambiguous sessions remain visible, without guessed history. Cursors reset on log/branch replacement. Existing Python cursors reset once when upgrading; clients must consume reset. Remote addresses use HC exec on the owning host and the same installed helper; RDR scopes to the selected device. The library is asynchronous; it does not poll or retain a service of its own.

Native tool result success is not work completion or independent verification. Pending screen and native question candidates are evidence, not authority to approve. Guarded send requires an explicit binding and live native session evidence, and accepts `idle` or `done`; `--queue` also accepts `working` and leaves the message in the runtime's own queue. Delivery is `confirmed` only when the runtime transcript or queue log then shows the text; otherwise it stays `unconfirmed`. Send readback now requires a newly observed native input digest after the pre-send cursor, rather than a timestamp or substring. `delivery_stage` distinguishes accepted, queued and unknown. `--request-id` provides a durable request identity; without it, the same binding and text derive the default identity. A duplicate returns the recorded outcome, even after confirmation. Deliberately repeating the same text requires a new request id. HC has no atomic compare-and-send for native session identity. Never blind-retry an unconfirmed send.

Use `herdr-tools send-receipt TERMINAL --binding HASH --request ID` (or `client.sendReceipt`) to read the original delivery stage without submitting text again. For recovery across a lost caller response, supply your own `--request-id` at send time. This reads the original target-bound receipt and does not require the session to still be running. An older claim, a missing record, or an unknown stage is not permission to retry. Accepted or queued describes native input delivery only, not turn completion. `send-wait` is a bounded read-only reconciliation probe over the pre-send native cursor; it can report a late matching input as evidence, but cannot settle an unknown request without a request-bound marker. It does not launch a turn, retry, or claim that a turn completed. The locked local claim stores the outstanding text before dispatch, uses a private file, never returns the text in a receipt, and removes it from the final record on immediate native acceptance. A restart or a missing record is not permission to send it again.


## Acceptance

- Contract tests: Claude/Codex/Pi, partial lines, pagination and branch resets, HC 0.1.23 list/get mismatch, guarded send/rebind, CLI/library equality, remote failures.
- Real tests: reinstall the **TS artifact**; repeat the prior iscc smoke against HC and all three runtimes, RDR MCP and actual Hoopoe Viewer; verify CLI installation and joint packaging. Exercise Pi branch switch and remote paths on reachable devices.
- Confirm the actual Hoopoe TS Core ref and package contract before direct-import integration. Do not claim the legacy Python compatibility path is that integration.
- Independent verification and production deployment remain separate from unit tests.

Reference: minchenlee/flockbook (MIT) for resolver, protocol and observation design. The implementation is independent. The validation report under validation/ is evidence for the initial Python baseline; not proof for the TS port. Only one maintained native-observation implementation remains in the final package.

## Coordinated product release

Use [`scripts/build-agent-release.sh`](../scripts/README.md) for one committed release containing this package, RDR, the Hoopoe TypeScript observation module and the transitional current host. The joint installer installs the exact shared package without recompilation. `skills/chief-time/core` now imports the library directly; its authenticated route adapter and bound-worker observation are a migration slice, not yet the running Hoopoe host.

## Flockbook capability alignment

See [the full capability and acceptance plan](validation/flockbook-parity.md) and the [P0 real-environment verification](validation/flockbook-parity.md#p0-real-environment-verification). The same library/CLI and the device-scoped RDR MCP tools expose `card`, `approve`, and `answer`.

Cards are read-only. A response is bound to the exact terminal, native session, blocked episode and native request; every key is preceded by a fresh screen check, and a host-local claim allows one writer across processes. Receipts report `submission`, `steps_sent`/`steps_total`, `stopped`, `prompt_state`, a `native_result` readback (`confirmed`, `declined`, `pending`, `unknown`), and the runtime's exact `native_answer` labels with `native_answer_match`.

Verified live on Claude Code 2.1.341 and Codex 0.177.3:

- Claude: single/multi-question pickers, multi-select with Other free text, mixed multi-select/single questions, review/submit, and one-time `Bash command` / `Create file` / `Edit file` / `Fetch` / web-search permission prompts (`1` allow once, `esc` deny; persistent-grant options are never used).
- Codex: Plan-mode `request_user_input` single/multi-question pickers, notes free text, and a pick together with notes (notes attach to the highlighted row); command-approval prompts allow once with `1`, deny with `esc`.
- Explicit unsupported: Pi native prompts (Pi has no question/approval UI and no installed extension), Codex multi-select, `request_user_input_async` (Codex accepts the call but opens no readable TUI prompt), clipped permission boxes, unknown layouts, and non-printable free text. Unsupported requests never receive guessed keys and are never converted into ordinary messages.
- Cross-machine interaction is not live-verified: this host has no second machine configured (`hc machine ls` is empty). The remote branch is covered by contract tests only.

No automatic or persistent grants. The global read-only Viewer has no interaction controls.

### Expanded read capabilities and attachment preparation

    herdr-tools history t123 --direction older --limit 80
    herdr-tools search t123 --query 'keyword'
    herdr-tools glance t123
    herdr-tools resources t123
    herdr-tools status t123
    herdr-tools commands t123
    herdr-tools attach t123 --binding '<native.binding>' --message 'Read this' --file /absolute/report.md

The attachment command returns `prepared_message` and target file references, not a sent message. Submit the exact prepared text through `send --request-id ID` with the same native binding. The local transfer uses HC put and verifies the destination digest; remote placement reports unverified destination hash until second-host evidence is available. Live probes on disposable Claude and Codex sessions confirmed that the runtime read the placed file and replied with its contents. The original file transport belongs to RDR, not this library.

Native read adapters cover Claude, Codex, Pi and the new OMP, Grok, Cursor and Antigravity formats. OMP 19.4.1 was live-verified for resolved identity, inspect, history, glance and status. Grok 1.0.98 is installed but signed out here, so its live session remains unresolved; Cursor and Antigravity binaries are absent. The unverified adapters are covered by contract fixtures, and their native mutation operations remain unsupported. OMP, Grok and Antigravity structured projections are bounded by the existing 8 MiB read budget; do not report a partial tree as complete.

### Native queue

`herdr-tools queue <terminal>` observes the native queue, reconstructing Claude enqueue/remove/dequeue/popAll events and checking the current screen. Codex and Grok are screen-only and cannot be safely withdrawn. `pull-queue <terminal> --binding HASH --request HASH` is available only for an exact verified Claude queue and empty native input. It uses Up, verifies the recovered text and durably saves the receipt, then clears only the exact observed input with individually gated Ctrl-U keys. Unknown/partial outcomes retain the text and never blindly retry; `queue-receipt` reads the stored result. The global Hoopoe Viewer only reads queue content. Live Claude 2.1.341 verification covered two queued messages: exact log plus placeholder read, Up plus gated Ctrl-U withdrawal, native `popAll` removal, empty composer/log, and an idempotent repeated request with no new keys.


## Structured blocking and interaction capabilities

\`list\`, \`inspect\` and \`status\` expose \`agent.blocker\` when HC reports \`blocked\` or \`error\`. The blocker records the reported HC kind, bounded message, turn and status timestamp. Its classified kind is question, permission, authentication, workspace_trust, runtime_error or unknown. This is reported evidence, not a root-cause diagnosis or authorization.

\`card\` retains the blocker even when the native interaction is unsupported or unresolved. Only reported question/permission episodes with a supported current native screen can return a ready request. Authentication, workspace trust, unknown blocked kinds and runtime errors are not Answer/Approve operations. A previous request cannot be used to act on a different kind of blocker.

\`commands\` includes \`interactions\`, a reference inventory of the Claude Code and Codex adapters. It is not a declaration that every installed version or live session supports every variant. The current ready Card determines the available options, whether free text is accepted, and whether one-time approval or denial is available. Consumers must not synthesize an answer from the inventory alone.

Hoopoe owns the decision to answer or approve and its durable authorization/acceptance records. Reuse \`binding\`, \`request_id\`, \`answer\`, \`approve\` and the native receipt; do not route a blocked question through ordinary Send, interpret an unresolved response as success, or add Agent-specific RDR semantics. Missing blocker/inventory fields from an older protocol-v1 helper mean unknown, not supported.

### Native interaction outcome

Use `herdr-tools interaction-receipt <terminal> --binding HASH --request HASH` to read the stored result of an earlier Answer/Approve, even after its prompt has closed. This lookup never sends keys or replays a request, and returns only status and the exact-answer match flag, not prompt, command or answer text. A missing receipt (legacy release, in-flight/crashed operation, or no matching record) is not evidence that the action did not happen. A pending or unknown receipt does not authorize a resend.

Every Claude and Codex tool result carries \`outcome\` on the native event: \`ran\` (the bound call executed, including a nonzero exit), \`rejected\` (Claude's exact native rejection text with \`is_error: true\`), \`aborted\` (Codex's ambiguous \`aborted by user\`, which may also be an interrupted run), or \`unknown\` (a result exists but does not prove either). A missing result is not an outcome.

\`InteractionReceipt.native_outcome\` carries the same value for the request's \`native_call_id\`, or \`null\` when no result was observed. For approvals, \`native_result\` is derived only from it: \`ran\` → \`confirmed\`, \`rejected\` → \`declined\`, everything else → \`unknown\`. A command failure with a nonzero exit is \`ran\`/\`confirmed\`; a hook block or tool error is \`unknown\`; \`aborted\` is \`unknown\` and must not be resent. For questions, an exact native answer map is required for \`confirmed\`; a missing map stays \`unknown\`.

Codex code-mode output is \`ran\` only when the bound \`exec\` result is a completed wrapper with a parseable integer \`exit_code\`, or when that result names a running cell and exactly one later \`wait\` call for the same cell has exactly one \`Script completed\` result with a parseable integer \`exit_code\`. The original exec call and result must be unique and untruncated, and no gap or turn boundary may fall between the call, the wait and its result. \`Script running\` alone, duplicate cells, calls or waits, a different cell id, a wait before the running record, generic \`ran\` output, an answer map, a missing exit code, or an aborted wait stay \`unknown\`. The original result event is backfilled when the link is proven, so history and the receipt agree. The link requires a complete session read from the start within the bounded read; a cursor page, a larger session, a partial record or a changed log stays \`unknown\`. Do not infer a result from prompt disappearance, generic error text, \`event_msg\` records without a call id, or \`is_error\` alone.

### Recover a helper crash

For a plain-text Codex or Claude Code send that must survive loss of the
executing helper, supply both `--request-id ID` and `--recoverable`.
This explicitly appends a visible opaque delivery marker to the outgoing
text; it contains neither the caller ID nor credentials. Do not use this mode
for slash commands, exact-byte prompts, or unsupported runtimes. Existing sends
without the flag keep their text unchanged.

If the native writer leaves a partial transcript record, recoverable Send
rechecks up to twice from the last complete cursor before dispatch, verifying
the original session binding on each sample. A verified `not_dispatched`
response means no terminal input was written by that attempt; retry the same
binding, request ID and payload after the transcript settles, never via legacy
Send. A disconnect or a missing ledger record alone does not establish
`not_dispatched`; reconcile ambiguous attempts first.

After an ambiguous send, call `send-wait` on the original binding and ID; it
reads the native input log and never sends another message. An exact marked
input can advance the original receipt to `accepted`; a same-text unmarked
entry remains only an observation. `accepted` means recorded native input,
not a completed model response. The stored receipt can then be read using
`send-receipt`. Older entries without markers are not upgraded by guessing.

For Answer and Approve, the helper checkpoints the exact bound native call
before sending keys. `interaction-receipt` can recover an exact native result
even if the helper died before writing its final receipt. A different answer,
ambiguous duplicate call ID, changed session, incomplete native read, or
missing result is not confirmation. Recovery never repeats keys. The answer
lookup returns a match flag, not the submitted text.
