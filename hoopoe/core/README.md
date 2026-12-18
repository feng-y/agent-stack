# Hoopoe TypeScript Core — Herdr observation slice

This is the first application-owned TypeScript module for Herdr observation, not a complete replacement for Chief Time's Python runtime. It imports `@feng-y/herdr-tools` directly from the same package artifact used by the RDR CLI. No second parser, subprocess wrapper for local reads, new HTTP listener, or task store.

- `HoopoeHerdr.handle`: attach to the authenticated target host's existing GET routes; global Viewer includes unadopted Agents and never receives the native send binding.
- `HoopoeHerdr.observeBound`: verify the logical member's HC identity against a native snapshot; return evidence or an explicit unavailable/unresolved/identity-changed state. Never infer task completion.
- Native delivery attribution, durable claims, scheduling, storage and permission policies remain in the application migration.

Build and test using the exact Herdr Tools tarball; the repository's `scripts/build-agent-release.sh` does this. Do not introduce a second application host. The current Python host's CLI compatibility remains until the target Core host actually replaces it. This module is available for the SuperAgent/Hoopoe migration branch to consume.

## Background Web Push

`HoopoePush` owns subscriptions, VAPID keys, decision/accepted-completion event deduplication, grouped completion notices (two or more accepted Todos in a tick; same-Thread batches keep the Thread link, mixed batches open the workbench) and invalid-device cleanup. It consumes canonical task snapshots from the host, not HC `done` or raw Agent questions. Existing Python host uses the same packaged `hoopoe-push` command through a thin compatibility adapter until TS migration; no new listening service. A single host serializes writes. First subscription baselines existing events. Partial catalog reads preserve deduplication for unavailable Threads while healthy Threads continue sending. When a device subscribes during a partial read, the first successful read of an unavailable Thread establishes its baseline. Provider acceptance is not proof that a particular phone displayed a notification.

### Enable on the running host

Install the coordinated release into a new Node prefix. Set `CHIEF_PUSH_HELPER=/absolute/path/node_modules/.bin/hoopoe-push` for the current Web service (or have the command on its PATH). For phone access, configure an existing authorized HTTPS reverse proxy/tunnel to the loopback service, preserving Host, and set `CHIEF_WEB_ORIGIN=https://exact-hostname[:port]`. The server still binds to loopback, checks this exact Host and Origin, and requires the existing authenticated session. Do not expose the loopback service directly. No proxy or TLS configuration is created by this change.

Open the HTTPS Hoopoe page, add it to the home screen on iOS, and opt in using the workbench sidebar. Send a test notification, then close the page and trigger a disposable Thread decision/completion to verify background delivery and the Thread deep link. Notification payload contains only event kind and thread slug, not decision text or transcript. The service worker does not cache conversation data. State lives in the private goal catalog `.push/`; do not copy its keys or subscriptions into the repository. Turn off this device's subscription from the sidebar. The current host retains its existing authentication lifecycle (after host restart, reauthenticate when following a notification if needed).

The tests prove subscription/state/transport contracts with an injected sender and installed-package startup. Actual iPhone/Android provider delivery and deployed HTTPS access are separate real-environment checks; do not declare them passed from mocks.

## Cross-machine Core v1

Run the coordinated package on both sides. Each machine owns its local Goal catalog. On the worker machine, run `hoopoe-cli core-peer-id` once as the owning OS user (with its ordinary Goal catalog configuration); this initializes a private catalog identity. Keep the same identity over upgrades. On the viewing machine, register the existing SSH alias, that identity, and the worker machine's absolute installed `hoopoe-core` path:

    hoopoe-core add lemon_32t "lemon_32t" lemon_32t <peer-id> /absolute/bin/hoopoe-core
    hoopoe-core list
    printf '{}' | hoopoe-core call lemon_32t status

The remote Core invokes its own installed `hoopoe-cli` adapter. If needed set `HOOPOE_LOCAL_CLI` in the remote Core's launch environment to the installed owner's CLI path. SSH must already work with BatchMode and an existing verified host key. Rename changes only the display label; remove only removes the local connection, not foreign tasks or runs. No remote HTTP listener, task database replication, or terminal writes are introduced. The first transport is SSH; RDR is not yet wired to this protocol.

The same authenticated local Web listener exposes `GET /api/chief/v1/machines`, then `GET /api/chief/v1/machines/<key>/status`, `.../goals`, `.../goals/<goal>/state`, `.../goals/<goal>/agents/<id>`, and `POST .../goals/<goal>/messages`. Set `HOOPOE_CORE_HELPER` if the installed Core binary is not on the Web process PATH. Existing local routes are unchanged. The remote message body includes the `served.profileId` read from that Goal, `messageId`, and `body`; the remote owner accepts it to its existing durable Hoopoe inbox. A queued receipt is not a native reply. A lost response is unknown; check the task or reuse the very same message ID, never generate a fresh request for the same message. The first slice does not expose remote approvals, artifacts or start/stop. The Web machine settings and task picker still need composition with these routes.

### Structured native runtime switching

The direct runtime host owns a Task's Claude Code or Codex conversation separately
from any Herdr terminal. A model selection changes the next turn on the same
native session. A runtime selection keeps the Task and its worktree, closes the
previous native writer, and starts a new provider session when the next message
is sent. The first message to that session carries a bounded prior conversation;
live tools and native approvals do not transfer.

Selections made during an active turn persist in the workspace runtime database.
They apply at the settled-turn boundary, not on transport acknowledgement or a
terminal status guess. An unknown input or outcome prevents switching; exact
Codex turn reconciliation can release the queue after restart. A transport
adapter without exact reconciliation cannot resolve an uncertain result by
sending it again. The direct host does not widen native permission settings.

Parity reference: Orca [queued structured chat switches](https://orca.dev/changelog/1-4-304)
and [provider handoff](https://github.com/stablyai/orca/blob/main/src/main/native-chat/agent-session-wire/operations/structured-agent-session-provider-handoff.ts).
This concerns structured execution and session switching, not migration of
an existing terminal session or autonomous Pipeline stage ownership.

### Native runtime acceptance gate

Run from the Core directory:

- npm test: the ordinary build and regression suite (including adapter tests).
- npm run test:native-parity: opt-in acceptance gate, with real subprocess exits
  and deterministic native protocol responses. It is expected to fail on the
  current implementation until the two identified defects are fixed. Do not
  turn these assertions into skips. No credentials or live provider access are
  required.

| Scenario | Acceptance evidence | Baseline |
| --- | --- | --- |
| Codex exits before native turn ID | Outcome remains unknown across restart; only one native send; switch stays queued | Pass |
| Codex exits after native turn ID; Core restarted | Resume exact session; use the original turn rather than the latest one; switch once without resending | Pass |
| Codex exits after native turn ID; Core stays running | Same recovery without restarting Core | Fails: keeps disconnected connection |
| Claude exits after native input | Do not infer success, send a replacement, or switch away on unknown outcome | Pass (safety only) |
| Claude changes between explicit model IDs | Second provider turn uses the selected model in the same session | Pass in fixture |
| Claude clears a model override | Effective model returns to native default rather than just clearing the displayed field | Fails: keeps old override |
| Native approval blocks queued switch | Current one-shot deny crosses the wire once; stale or mismatched approval never takes effect | Pass in fixture |

Separate acceptance once implemented: Claude exact-turn transcript recovery
after both child exit and Core restart; Workbench approvals, question options and
interruption with stale-ID and duplicate-action checks; queued follow-ups
persisting across restart and pausing on failure; real Claude model changes and
a workbench session renewed on Mac and a remote workspace. The fixture tests
above do not substitute for these browser and real-provider checks.
