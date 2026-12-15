# Herdr Tools — Flockbook capability alignment

Baseline: Flockbook 45924fcc3d69c6d6da21039e3be09717f2fb75d3 ([protocol](https://github.com/minchenlee/flockbook/blob/45924fcc3d69c6d6da21039e3be09717f2fb75d3/herdr-app/docs/protocol.md)). Current shared library is the single TypeScript source; Hoopoe imports it, RDR uses its CLI. All capabilities below are in the product alignment scope. Ownership is separated to avoid copying other components. Do not treat similar names or a mock test as native-runtime parity.

## Delivery plan and acceptance

| Work | Capability | Owner | Acceptance |
|---|---|---|---|
| P0 | Card / pending / Answer / Approve / deny | herdr-tools | Real request ID or verified active screen bound to terminal, runtime process, session and request. Claude screen-only questions, Codex native tool calls, permission prompts, single and multi-question, multi-select, Other/free text, precise one-time approval/deny where supported by each Runtime. Read-only discovery sends no keys. Fresh request/identity and focus checked before every key, no automatic broad grants; concurrent calls claim once, lost reply never blind-retried, partial steps exposed, native result readback distinguishes confirmed/unconfirmed. |
| P0 | Send / receipt / native queue | herdr-tools | Ready/done semantics grounded in HC; reject nonempty draft or unknown target, explicit request-scoped submission, native queued vs delivered status and safe readback, no duplicate delivery. Queue read/withdraw only where runtime can prove exact content and focus. Attachments use existing authorized RDR transfer. |
| P1 | Feed + older/newer + search | herdr-tools | Bounded forward/backward native pages with opaque cursor bound to session, file and branch. Search returns source event/offset, exact result boundaries, no guessed session. |
| P1 | Glance + Resources | herdr-tools | Turn-scoped deterministic facts, tool/result correlation, last failure and test evidence, typed PR/MR/docs/artifacts/commands with source references. No work-completion verdict. |
| P1 | Session resolver + runtime status | herdr-tools | PID/start/core and current native log identity, session switches/restart/closed-log, multi-host and Linux/macOS; model/effort/context/cost only when actually available. Cache only with invalidation and measured benefit. |
| P1 | Commands / skills discovery | herdr-tools | Read native configured paths, built-in vs dynamic/unknown capability and origin; no duplicate Skill installation. Detect commands opening a picker, don't dispatch as ordinary text. |
| P1 | Attachments / picture / open-check | herdr-tools + RDR | Typed artifact/file refs and media availability; use RDR's existing authorized file transport, no unrestricted arbitrary path expansion. Verify actual native attachment handling. |
| P1 | Runtime coverage | herdr-tools | Claude Code, Codex, Pi first; assess and implement native adapters for Flockbook's Grok Build, Cursor, oh-my-pi, Antigravity CLI on available environments, explicitly report unsupported native actions and missing fixtures. |
| P2 | Summary / model selection / usage | Hoopoe using its existing Runtime/SuperAgent | Optional model synthesis from bounded facts, native model discovery, usage accounting; no parallel model execution framework inside herdr-tools. |
| P2 | Helper version/install/remove/update | coordinated release + RDR | Same Git-built npm artifact for Library/CLI, check exact protocol/version/provenance on owner host, scoped install/remove/update with existing deployment. |
| P2 | Read-only Viewer, Overview, Needs you, Since you left, resources, mobile, notifications | Hoopoe | Existing UI and notification/remote-access infrastructure, real pending/history/resource evidence, no duplicate Flockbook UI/server. User interactions in the authorized task/decision surface; global native Viewer remains read-only. |

## Execution state

- Implementation: shared interaction contract, guarded exact-request input, cross-process claim, and multi-step gated input. Live-verified adapters cover Claude single/multi-question, multi-select without Other, Other free text, review/submit, and one-time Bash/Write/Edit permission prompts; Codex Plan-mode `request_user_input` single/multi-question and notes free text. **P0 is not complete**: cross-machine interaction, more permission/tool layouts, Claude multi-select with Other, Codex multi-select and pick+notes, `request_user_input_async`, Pi native prompts, and exact answer-content verification inside the receipt remain open.
- iscc verifies current HC/Claude/Codex/Pi screen and log fixtures, expands actual request adapters and proves native readback including permission requests, multiple/Other answers, races, request changes, ambiguous screens, no-input-on-error and concurrent retries. Never exercise approvals on an existing user Agent; use disposable fixtures. Keep sanitized evidence, no private transcript or credentials.
- Remaining capability rows are not excluded. Implement in dependency order; progress updates cite actual commits/test evidence. User authorized broad capability alignment, not automatic approval of every native action. No production install or deployment from this plan.

## P0 real-environment verification

Date: 2026-12-13. Disposable sessions only; no existing user Agent was read for approval or sent any key. Native transcripts and credentials are not reproduced here.

Environment: HC 0.1.23 (core `c922a0f77865`), Claude Code 2.1.341 (`--permission-mode manual`), Codex CLI 0.173.0 (Plan mode), Pi 1.7.0 (no packages installed).

### HC primitives

- `hc keys <terminal> <keys...>` delivers named keys (`enter`, `esc`, `tab`, `down`, `space`) and single characters; `space` is the key name for a space. A digit is a normal key, not a command.
- `hc read --json --lines 0` returns the visible screen only (`complete: true`); history is excluded, so the current picker is never taken from scrollback.
- Blocked episodes report `status.kind` (`question`, `permission`, `auth`) with a stable `turn` and `status_ms` for the episode. `status_ms` did not change while moving between questions.
- The existing strict screen check (terminal, core, session binding, turn, status_ms, visible screen) was re-run before every key.

### Live findings and fixes

The first implementation matched invented fixture layouts, not the real TUI. It failed on every real Claude picker and permission box. Fixed against live screens:

- Claude picker: header is `Ask · <header>` (single) or a tab bar `Ask  <h1>  <h2>  Submit`; options are numbered rows with optional `[ ]`/`[✔]`; the last numbered row is Other (`Type something else`, or the typed text); multi-select adds an unnumbered `Submit` row; the footer changes with mode (`enter to select`, `space to toggle`, `enter to submit · ctrl+g`, `enter to confirm`). The parser now requires exactly one focus mark and a footer consistent with the focus.
- Claude review screen: `<header>:  <answer>` lines plus `1. Submit answers`. It is the same request as the picker; waiting for it and pressing `1` submits multi-question and multi-select cards.
- Claude log binding: an outstanding `AskUserQuestion` tool call names the full question list and call id. The screen must match the displayed question's text, header, options and mode exactly. Screen-only reading remains available only when the log has no AskUserQuestion call; multi-question screen-only is unsupported.
- Claude permission box: real prompts are `Bash command` / `Create file` / `Edit file` with a description or target, two `╌` rules, a `Do you want to …?` line, 3–4 numbered options and a footer with extra hints. Option 1 is one-time allow; the last option is No; middle rows are `Yes, and …`. `1` approves once (verified: command ran / file created / edit applied), `esc` denies (verified: command did not run, edit not applied, native result `is_error: true`). The log tool call is bound when its command or target matches exactly.
- `tab` to amend changes option 1 to `Yes, and tell Claude what to do next` and drops `tab to amend` from the footer. The card is then `unsupported` and a previously captured request is rejected as `changed` with zero keys.
- Codex resolution: Codex 0.173 keeps its rollout closed and uses `state_5.sqlite`; the open-file route found nothing. Added a bounded fallback that accepts exactly one rollout whose `session_meta` cwd matches the terminal and whose start is after the terminal was created (`codex_rollout_start`). Two candidates stay unresolved.
- Codex picker: `Question k/n (m unanswered)`, exact rows, Codex's own `None of the above` row, exact key lines (notes closed or open). The outstanding `request_user_input` function call supplies question ids/options; the screen must match the current question exactly. Digits answer single-choice questions and the last answer submits all; `down`×n, `tab`, text, `enter` answers through the notes row.
- Multi-step input: each step carries the expected screen state (question index or review). Every step re-runs the full fresh check before its keys; committing keys (`tab`, `enter`) are never sent in the same step as text. A failure after some keys returns a partial receipt (`steps_sent` < `steps_total`, `stopped`) instead of retrying.

### End-to-end results

All actions used the same compiled library/CLI. `native_result` is read from the runtime's own tool result for the bound call id.

- Claude single choice: one step, answer `Blue`, native result present.
- Claude multi-select: three steps (digits, `tab`, `enter`), answer `Red, Green`, native result present.
- Claude two questions: three steps (two digits + review `1`), answers `Red` / `M`, native result present.
- Claude Other: three steps (Other digit, text, `enter`), answer `teal`, native result present.
- Claude permissions: allow-once for Bash (file created), Write (file created), Edit (file changed); deny for Bash (no file) and Edit (file unchanged). Receipts `confirmed` / `declined` matched the native result.
- Codex single choice, two questions, and notes free text: one, two, and four steps; native outputs `Blue`, `Red`/`M`, and `None of the above` + `user_note: teal`.
- Concurrent claim: two CLI processes answering one live permission. Exactly one key was sent; receipts were `hc_returned` and `already_claimed`; only the winner's effect was observed.
- Lost reply: a wrapper around `hc` forwarded `keys` but exited without the reply. The receipt was `submission: unconfirmed`, `stopped: unconfirmed`, `native_result: confirmed` (the key had landed); the claim stayed on disk and a retry did not send a second key.
- Stale/amended request: the card was captured, the prompt was put into amend mode, and the old request was rejected as `changed` before any key.

### Explicitly unsupported (no guessed keys)

Pi question/approval prompts (Pi 1.7.0 has no such tool and no installed extension; the bundle has no question/approval concept), Codex multi-select, `request_user_input_async` (Codex accepts the call but opens no readable TUI prompt), permission boxes whose top rule is off screen, unknown tool/header layouts, and free text outside printable ASCII. `card` returns `unsupported` and `answer`/`approve` throws `unsupported`; nothing is sent and the request is never re-sent as an ordinary message.

### Tests and remaining gaps

- `npm test` in `herdr-tools`: 21 passed (12 contract + 9 interaction), including all live fixtures above and the claim/stale/lost cases.
- RDR focused suite (`test_mcp.py`, `test_rdc_compat.py`): 20 passed, 1 skipped. The three new MCP tools keep their read-only/execute annotations.
- Remaining: cross-machine interaction (`hc machine ls` is empty on this host). Round 2 below closes the earlier label-readback and combination gaps. The global Viewer remains read-only.

### P0 completion round 2 (2026-12-13)

Environment: HC 0.1.23, Claude Code 2.1.341 (`--permission-mode manual`), Codex CLI 0.177.3 (upgraded from 0.173.0; Plan mode re-verified), Pi 1.7.0. All probes used disposable terminals killed afterwards; no other Agent was read or approved. Commands were read-only except deliberately created files under a task-private `/tmp` directory.

Verified live and implemented:

- Claude multi-select + Other: digits toggle picks, the Other row is the last numbered row, typing opens its editor, `enter` confirms the text and moves focus to `Submit`/`Next`, the next `enter` submits or advances. Live answer `Red (red), teal`; receipt `native_answer: {"q0": ["Red (red), teal"]}`, `native_answer_match: true`.
- Claude mixed multi-question: a multi-select question advances with `tab` (no enter); a single question advances on its digit; a single-choice Other advances on its editor `enter`. Mixed multi-select/single and single-Other/single flows both completed 4/4 and 5/5 steps with exact labels.
- Codex choice + notes: `down`×pick, `tab`, text, `enter`; notes attach to the highlighted row. Pick 0 needs no `down`. Live `Blue` + `user_note: teal`, pick 0 + note, and notes on the first of two questions all returned `confirmed` with exact arrays.
- More approval types: Claude `Fetch` (WebFetch) and `Tool use` web search, bound to the outstanding `WebFetch`/`WebSearch` call by URL/query; Codex command approval (`Would you like to run the following command?`) bound to the `exec` call's `cmd`. Allow-once `1` executed the fetch/search/command; `esc` denied (fetch rejected, file absent). Persistent-grant rows are never selected.
- Exact answer readback: `native_answer` carries the runtime's own labels; `native_answer_match` compares them with the requested picks/Other. Claude denial text (no `is_error`) is now classified `declined`, as is Codex `aborted by user`.
- Send/queue: `herdr-tools send` accepts `idle`/`done`; `--queue` also accepts `working` and leaves the text in the runtime's own queue. Delivery is `confirmed` when the transcript shows the user message or Claude's `queue-operation` enqueue; otherwise `unconfirmed`. A host-local claim keyed by binding + text returns `already_sent` for a concurrent or retry duplicate while the first is in flight/unconfirmed; a confirmed delivery releases it. Live: direct send `confirmed`; queued send during a running turn `confirmed`; two concurrent identical queue sends produced one `confirmed` + one `already_sent` and one enqueue record.

Live receipts (sanitized): Claude multi/Other and mixed answers `native_result: confirmed`, `native_answer_match: true`; Codex choice+notes `native_answer_match: true`; Fetch/WebSearch/Codex-command approvals `confirmed` with the expected side effect or rejection; queued send `native_delivery: confirmed`.

Not verifiable here:

- Cross-machine: `hc machine ls` is empty and no disposable second host exists. Adding a same-host `--via` machine would not exercise a real second host and risks the shared HC core, so the remote branch remains contract-tested only.
- Pi: `pi list` shows no packages; the installed extension files register no question/approval tool, and Pi has no built-in one. The `tool_approval_requested` status in `orca-agent-status.ts` reports another product's event, not a Pi TUI prompt.
- `request_user_input_async`: the call exists in the Codex 0.177.3 binary and is accepted in Plan mode, but it completes the turn without a visible picker or blocked status, so there is no native prompt to bind or answer.

Tests after round 2: `npm test` 25 passed (12 contract + 13 interaction); RDR focused suite 20 passed, 1 skipped.

### CI note

On `97223ab` (docs-only) the rdr platform matrix failed one macOS 3.10 job at `tests/test_account.py::test_unauthenticated_request_still_logs_rpc_method` (`StopIteration`: the `initialize` event was not yet in `gateway.log` when the test read it). The same matrix passed on the parent commit, and the test reads the log immediately after the response while the gateway writes it asynchronously, so this is a timing flake in the rdr account suite, not a herdr-tools regression. The other three platform jobs and both Herdr Tools jobs passed.

## Alignment increment: runtime, attachment and application surfaces

- Source `3b400cf`: merges the second P0 live-verified changes with history/search/glance/resources/status/commands/open-check/picture, OMP/Grok/Cursor/Antigravity read adapters, and attachment preparation. Herdr Tools, Chief Time verification and RDR platform matrix all passed at this commit. [Joint build](https://github.com/feng-y/skill/actions/runs/49129372179), [Chief Time](https://github.com/feng-y/skill/actions/runs/49129372165), [RDR](https://github.com/feng-y/skill/actions/runs/49129372048).
- Direct HC probe: temporary terminal, local file placed with `hc put --json`, returned path/bytes and independently verified destination SHA-256; probe and temporary files cleaned. The attachment adapter uses this primitive and returns a prepared message for the existing guarded Send, not a native delivery claim. Native agent consumption of a real attachment still requires validation.
- Runtime environment: Grok 1.0.98 and OMP 19.4.1 installed. OMP actual native file shape inspected without exporting user transcript text: title then session header, model_usage and activeLeafId. Cursor/Antigravity logs and running binaries absent on the checked host. All four added parsers have deterministic contract tests; live session resolution and input remain separate acceptance items.
- Send correction after round 2: the prior time-window substring readback and expiry-based claim are retired. Source `3b400cf` uses pre-dispatch cursor and exact input digest, and retains durable request claims even after confirmation. The newly changed Send behavior must be verified live again. Queue acceptance is not execution of the queued message.
- Source `05efa10`: adds read-only overview, Needs you filter, browser-local seen marks and bounded since-you-left facts, opt-in foreground-page notifications, and installable mobile launch metadata in the existing Viewer. No separate service, new authority, or private-log offline caching. Joint build passed; actual browser/mobile validation is pending. Browser notifications only work while the page is running, not reliable background push.

Remaining acceptance: native queue inspect/withdraw; live recheck of new Send receipt and attachment consumption; live OMP/Grok plus available extended-runtime interaction adapters; cross-host operation; actual Hoopoe model-generated summary and background mobile notification integration with its existing Runtime/host (current TS core is still a migration slice). All remain in scope; the PR is a draft and has not deployed.

### Increment round 3 (2026-12-13): queue withdrawal, attachments, extended runtimes

Source: PR #236. Environment: HC 0.1.23, Claude Code 2.1.341, Codex CLI 0.177.3, Pi 1.7.0, OMP 19.4.1, Grok 1.0.98. Every native session below was disposable and task-private; no other Agent was read or keyed.

Queue:

- Claude 2.1.341 shows the pending state only as the composer placeholder `Press up to edit queued messages`; it does not print the legacy `ctrl+enter to send now` hint. The queue parser now accepts that placeholder together with an exact queue-operation log (`source: log`), while still requiring every item text to fit the visible composer before a pull.
- Two real queued messages were read with `state: visible`, `items: 2`, `pullable: true` and a deterministic request id. `pull-queue` returned `state: pulled`, `text` equal to the two exact messages, `keys_sent: 4` (Up plus three gated Ctrl-U transitions). The native log gained one `popAll` per item, the composer and queue log were both empty afterwards, and `queue` then returned `state: empty`.
- Repeating the same `pull-queue` request returned the stored `pulled` receipt with no new keys; an unknown result is never retried. A queue read after withdrawal returned `empty`, not a guessed list.
- Codex 0.177.3 does not render a `Queued follow-up inputs` section in this environment; queued text appears as ordinary user rows, so the screen-only Codex reader reports `unknown` rather than inventing a queue. Grok withdrawal remains unsupported by upstream design and no withdrawal key is guessed.

Send receipt:

- Exact cursor/digest confirmation verified live at this head: a direct Codex send returned `delivery_stage: accepted`; a wrapper that forwarded `hc send` and then dropped HC's reply returned `submission: unconfirmed` with `delivery_stage: accepted`; retrying the same request id returned `already_sent` without another native message; the same text with a new request id returned `accepted`.
- Claude queued sends during a working turn returned `delivery_stage: queued` from `queue-operation` records.
- Claude Code wraps multiline typed input in `<pasted_content id="..."> … </pasted_content id="...">`. `inputDigest` now removes only a complete matching paste envelope before removing the complete HC envelope. This fixed false `unknown` receipts for multiline and attachment messages without substring matching.

Attachments:

- `attach --file` placed the file with HC `put`, verified the returned destination SHA-256 locally, and returned `state: prepared`, `native_delivery: not_sent`.
- Sending the exact `prepared_message` with `send --request-id` returned `delivery_stage: accepted`. The disposable Claude agent used its Read tool on the returned path and replied with the file's first line; the tool result showed the exact token. The same flow on disposable Codex returned `accepted`, and Codex read the file and replied with the token.
- Probe source files and staged destination files were removed after the probes.

Extended runtimes:

- OMP 19.4.1 resolved a live native session from its open session file (`source: open_file`); `inspect` returned the user and assistant records, and `history`, `glance` and `status` read the same session. No OMP mutation was attempted.
- Grok 1.0.98 starts but is signed out (`Sign in to Grok`), and produced no native session evidence; `inspect` therefore remained `unresolved` with no events. Grok live identity/history and queue remain an authentication boundary, not a guessed session.
- Cursor and Antigravity binaries are absent on this host. Pi 1.7.0 still has no native question/approval prompt, and a plain `pi` launch has no `CHIEF_PI_SESSION_REF`, so Pi native send stays `unresolved`. No keys were sent to Pi.
- `hc machine ls` is still empty; cross-host operation remains unverified.

Tests at this head: `npm test` 55 passed (including the placeholder-only queue, paste-envelope digest, queue log and withdrawal contract tests).

## Claude Code 2.1.329 single-select layout (2026-12-13)

Remote acceptance on main `84851a1` used the same CI tarball in isolated Node prefixes on two hosts. On one host, a disposable Claude Code 2.1.329 terminal had a real blocked `AskUserQuestion` and a resolved native session, but `card` returned `unsupported`. The visible screen had the left picker plus a fixed right stats sidebar. Sanitized left-side sequence:

```
────────
☐ Color

Choose the acceptance probe color
❯ 1. Blue
     <description>
  2. Green
     <description>
  3. Type something.
────────
  4. Chat about this

Enter to select · ↑/↓ to navigate · Esc to cancel
```

The right sidebar started with `agent steps hit read write` / `turn steps hit span`; later rows contained only the fixed `│` column. The old parser required an `Ask ·` header and treated the last nonempty line as the footer, which selected a sidebar row.

Fix: `projectFixedSidebar` strips a right pane only when one column carries a contiguous `│` border (at least 8 rows) and that pane carries both stats headers. It never strips pipes globally. The picker then accepts the `☐ <header>` form, stops options at the rule, treats `Chat about this` as a numbered non-option and rejects it if focused, and supports this layout only as single-select with the exact `Type something.` Other row. Existing native-log binding, request/identity gates, focus checks and screen-only rules are unchanged. Unsupported old layouts return `unsupported` with no keys.

Focused regression: positive with the exact sidebar + layout; negatives for missing stats evidence (no projection), marked `Chat about this`, missing separator, and a multi-select log. `node --test tests/interaction.test.mjs` passed 13; `contract.test.mjs` passed 14. Build passed with TypeScript 5.9.3.

Remote follow-up (PR #240): the `5c2d405` CI package resolved the original blocked Claude 2.1.329 question through the existing RDR process channel. Selecting Green with one numeric key returned `native_result: confirmed`, `native_answer_match: true`. The same session advanced to a Bash permission box with the fixed statistics sidebar and reversed `Esc to cancel · Tab to amend` footer. Source `4d12fde` adds a narrowly scoped legacy Bash approval adapter requiring that projection, the observed footer, the normal one-time/deny options, and exactly one outstanding native call whose single-line command exactly matches the screen. Unverified legacy Other/free-text input is rejected before any keys are sent. The candidate tarball (SHA-256 `539d3e91ebe142d8545e26aac8dcd9e98c1663395dff3a8c7349ca0f0ef2b782`) was checksum-verified on the remote host. A one-time approval returned `native_result: confirmed`; the exact marker file and native non-error tool result were independently verified, and the same Agent/session advanced to done. Focused interaction and contract tests passed 28/28; TypeScript build passed. No RDR changes or new Agent-specific remote interfaces were needed. Actual network interruption, legacy free-text and other legacy permission layouts remain unverified; no production CLI switch was performed.

## Background Web Push (Hoopoe application owner)

User confirmed background push is required. Implemented TypeScript `HoopoePush`, same-host compatibility bridge, opt-in per-device subscription, test notification, service worker and Thread deep link. Triggers are canonical user-facing decisions and accepted Todo completion, not each HC Agent done/blocked transition. Reuses existing Hoopoe Web host and exact configured HTTPS origin; retires the foreground raw-Agent notification. Private persistent subscription state, provider allowlist, event deduplication, completion grouping, retry and expired subscription cleanup; partial Profile reads do not block healthy Threads. Uses pinned Web Push package included in the same coordinated release. See [Core deployment and acceptance](../../skills/chief-time/core/README.md#background-web-push). Actual closed-page iPhone/Android delivery, HTTPS proxy and notification deep-link need real device verification. No production install yet.

## Web Push candidate verification (2026-12-13)

Source: `490e0cb` (PR #236), built with `scripts/build-agent-release.sh`. The coordinated release manifest records all four artifacts and source commit; the installed candidate Node prefix reported `hoopoe-push` enabled with VAPID keys. No production service, profile, or mobile configuration was changed.

Completion grouping (`HoopoePush`, focused tests):

- Two or more accepted Todos in one tick are one completion notice. A same-Thread batch keeps `thread` and its deep link; a mixed-Thread batch sets `thread: null` (workbench overview). One decision or one completion remains a direct Thread notice.
- Focused tests cover two same-Thread completions, two cross-Thread completions, and a decision sharing a snapshot with completions; `npm test` in the installed Core package passed 11 tests. No configuration option was added.

Candidate host (loopback, isolated catalog):

- Authenticated session over HTTP set `HttpOnly; SameSite=Strict; Path=/api/chief/v1/` (no `Secure` on HTTP). Unauthenticated push status returned 401; wrong Host and missing Origin returned 403.
- `/push/status` returned the VAPID public key; a validated P-256 subscription was stored; private state was mode `0700`/`0600`. A synthetic Apple endpoint was rejected by the external provider (`accepted: false`), which proves the transport attempted delivery but not provider acceptance.
- Desktop Chrome loaded the authenticated page, registered `hoopoe-sw.js` with scope `/`, and stayed a secure context on localhost. `PushManager.subscribe()` against a real external push provider did not complete in this headless persistent Chrome environment (no endpoint, no subscribe POST); real subscription/provider delivery is not verified.
- Chrome DevTools Protocol `ServiceWorker.deliverPushMessage` delivered a synthetic push to the registered worker. The worker displayed the notification with title `Hoopoe · 任务已验收`, thread `thread-a`, and `data.thread: thread-a`. This is simulated push input, not an external provider delivery.
- Navigating to `/?thread=thread-a` rendered the exact Thread. The OS notification-click handler itself was not executed in headless Chrome; only its target route and payload were verified.

Deferred / not verified: iPhone Home Screen install and lock-screen delivery, mobile permission interaction, a real external push-provider acceptance, an actual notification click, and HTTPS Secure-cookie/Host through a reverse proxy. These are not claimed as passed and do not block the non-mobile code review.


## Structured interaction evidence (2026-12-14)

The Claude Code and Codex adapters now retain the HC 0.1.23 reported blocker on Agent observations and interaction cards, including non-actionable states. The reference interaction inventory is distinct from the live Card. A missing or unclassified HC kind, authentication, workspace-trust prompt or runtime error cannot enter the Answer/Approve path. Error state does not prove an environment root cause.

Focused interaction, contract and metadata suites passed 34/34. New fixture-based checks cover both runtime families, stale-request rejection on non-actionable blockers, zero dispatched keys, Codex Card/Answer with an exact native answer receipt, and adapter capability differences. This is contract verification; live validation of the new candidate package and Hoopoe's automatic decision/authorization flow are separate acceptance work.

## Native interaction outcome evidence (2026-12-14)

The component now classifies the result of the bound native call instead of treating every `tool_result.is_error` or loose denial text as a user refusal. `ran`/`rejected`/`aborted`/`unknown` is carried on Claude and Codex `tool_result` events and as `InteractionReceipt.native_outcome`; `native_result` for an approval is derived only from that value. A missing result is `null`, not an outcome.

Counterexamples covered:

- Claude allow followed by `Exit code 1` (`is_error: true`) is `ran`/`confirmed`, not `declined`.
- Claude hook block or `<tool_use_error>` (`is_error: true`) is `unknown`; it did not run.
- Claude exact `The user doesn't want to proceed…` with `is_error: true` is `rejected`/`declined`; the same text without the native flag is `unknown`.
- Codex `aborted by user after …` is `aborted`/`unknown`, never a confirmed denial; an interrupted run writes the same text.
- Codex code-mode `Script running with cell ID …` is `unknown` unless the original exec call and result are unique and untruncated, exactly one later `wait` call names the same cell, and that call has exactly one `Script completed` result with a parseable integer `exit_code`; then the original result is `ran` (including nonzero). Duplicate cells, calls or waits, an incomplete duplicate wait, a different cell id, a wait before the running record, generic `ran` output such as `Process exited with code`, an answer map, a missing exit code, a gap, a turn boundary, and an aborted wait stay `unknown`. A completed bound `exec` wrapper with a parseable integer `exit_code` is `ran`; `event_msg` records without a call id are not attributed.
- Codex answer output with an exact native `answers` map is `ran`; a question result without a parseable answer map is `unknown`.

Local refusal contract (verified by the `respond` path and zero-send tests): `invalid`, `changed`, `not_agent`, `unresolved`, `ambiguous`, `unsupported`, `not_ready` and `limit` are thrown before the first key. After a key, request changes return a partial receipt rather than an `ok:false`; an HC transport failure is `unavailable` (or `unconfirmed` in the receipt), so the caller treats it as unknown. The CLI maps any non-HerdrError to `unavailable`.

Live validation used disposable Claude Code 2.1.341 and Codex CLI 0.177.3 sessions with HC 0.1.23 and the locally packed candidate:

- Claude question: `native_result: confirmed`, `native_outcome: ran`, exact Green answer `native_answer_match: true`.
- Claude nonzero-exit Bash: `confirmed` / `ran`; explicit deny: `declined` / `rejected`, marker absent.
- Codex Plan-mode question: `confirmed` / `ran`, exact Green answer.
- Codex allowed command: `confirmed` / `ran`, marker present; denied command: `unknown` / `aborted`, marker absent; nonzero-exit allowed command: `confirmed` / `ran`.
- `inspect` history exposed the same outcomes on the bound tool results.

Focused suites (contract, interaction, history, extended runtimes, metadata) passed 48/48. t26m's frozen patch was used as reference only; the committed component defines `unknown` explicitly, preserves the exact native rejection requirement, and treats Codex abort as ambiguous.

Follow-up from t26m's captured real Codex sequence (approval took 32.6 s; `call_A` output was `Script running with cell ID 1`; a later `wait call_B` used `cell_id: "1"` and its result was `Script completed … {"exit_code":0}`): the component now backfills that unique cell link in `readEvents` and in `readHistory`, so `native_result` is `confirmed` / `native_outcome` is `ran` instead of `unknown`, and inspect/history agree. The exact sanitized sequence and the ambiguity counterexamples are covered by the contract and interaction tests (65/65 focused tests pass on latest main). This closes the >30 s Codex approval boundary when the whole session is readable in one bounded read (at most 8 MiB) and the evidence is complete. A cursor page, a larger session, a partial/trailing record, a changed log, or any duplicate/ambiguous cell, call or wait remains `unknown`. It does not attribute the unbound `event_msg item_completed` record.

Independent merge review found incomplete duplicate waits, cross-turn results, unrelated answer maps, reversed events, unreadable records, duplicated wait call IDs across cells, and a result before its wait could produce false confirmation. The final implementation indexes every native call/result identity before validation, requires a unique origin and wait, rejects ambiguous evidence, and checks complete bounded log bytes before linking. Focused contract/interaction/history tests passed 43/43; no extra production approval or physical network interruption is claimed.
