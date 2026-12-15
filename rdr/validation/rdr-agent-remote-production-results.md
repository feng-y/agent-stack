# Agent remote production alignment — 2026-12-14

Release source: 37f3e56686ca13714a82ee3dd7417c4b69613c81.
CI artifact run: 49191813750. The manifest and all four artifact digests were verified.
Herdr Tools SHA-256: 0bb72d5bfa3fab47572ab17780648a9a5407799fe36dd151e6d86d3b5d37f301.
RDR wheel SHA-256: 39b21cb2bbca66cc13e5858e0855056d73fc8bf622a5f17000db7847d3e0cb72.

## Observed production behavior

- Two Linux Agent hosts installed the same TypeScript package (protocol 1); doctor/list passed. Previous Python launcher retained for rollback.
- Account Gateway upgraded from c5658f9 to 37f3e56. First start failed with systemd 203/EXEC due to root-only candidate venv permissions. Automatic rollback succeeded. Group read/traverse permission was granted only to the new environment; import and CLI help passed under the service user. Second cutover succeeded with service active and unauthenticated HTTPS 401.
- All four persistent devices returned Ready. Device Runtime PIDs and epochs were unchanged. Actual start/read probes returned exit 0, EOF and the exact marker on 4/4 devices. Offline Mac excluded.
- Claude Code 2.1.329: real remote Answer confirmed/ran with exact Green answer; one-time Bash Approve confirmed/ran with independent marker verification. Stale approval rejected.
- Codex 0.173.0: real remote Plan-mode Answer confirmed/ran and exact Green answer matched. Remote Approve retest was blocked by the tool platform; previous local approval evidence is not a substitute.
- No existing user Agent received test input. Disposable Agents and test directories cleaned.

## Recovery and scope

- A running process survived the first Gateway restart and rollback. Recovery via the original execution ID and epoch returned the same PID, exit 0 and complete cursor output. Identical retained start returned reused=true, same PID; independent marker count 1. Final Gateway duplicate probe likewise returned reused=true.
- Device Runtime reports cap 16 finished records, TTL 3600s; a prior completed record later returned not_found after additional calls. not_found is not proof of non-execution.
- At this initial release checkpoint, actual network loss during native key delivery and production remote Codex Approve were unverified. HC cross-machine routing had not yet been exercised. Evidence used the existing RDR MCP process channel to both physical Agent hosts.
- No new RDR Agent interface, device Runtime restart or production Hoopoe migration.

## Follow-up

- Versioned account Gateway release script includes effective service-user preflight, unit backup, atomic version switch, automatic rollback and explicit rollback; staging also checks service identity.
- New preflight was run against the already installed production release: service-user import and CLI entry point succeeded, and Gateway PID was unchanged. This did not exercise a second live switch.
- Herdr Tools interaction regression: 18/18 passed. New injected transport-loss case records the native Answer before losing its receipt; the result remains confirmed and a fresh client cannot replay the closed request. This is controlled fault injection, not a physical production network interruption.
- Isolated release transaction tests: 3/3 passed (permission refusal, startup failure/automatic rollback, successful switch/explicit rollback). RDR contract lint and shell syntax passed.


## Release 11fc918 and cross-host acceptance (2026-12-14)

Source: 11fc918dae1a04b352e38bd19bf4de0d99e7c8b1 (PR #246).
Main CI artifact run: 49211174727.
Shared Herdr Tools tarball SHA-256: 45ac457923139b6dfc17e5e1aba194c9b0152ba7efc73f51929212f282816069.

- Five devices installed the same verified TypeScript helper and passed actual doctor/list. The Mac uses an isolated Node 22.23.2 without replacing its existing Node 24.2.0. All five devices were Ready; no device Runtime restart. Gateway remains 37f3e56 and release tooling d727410 because the RDR runtime code did not change.
- Cross-host preflight used the Mac's existing HC SSH connections to all four Linux devices. The first probe exposed a missing helper on the primary Linux HC Core's effective PATH, despite a successful interactive-shell install. An entry in /usr/local/bin now points to the existing versioned launcher; the Core was not restarted. All four native HC exec doctor probes passed afterwards.
- Real Claude Code 2.1.329 on the remote Linux host: Card and Answer through machine/terminal returned exact Green, confirmed/ran; one-time Bash Approve confirmed/ran and the independent marker matched. Replaying the closed approval returned changed.
- Real Codex 0.173.0 on the primary Linux host: a benign read-only printf produced a native command-approval card under the normal configured approval workflow. Mac Herdr Tools invoked the exact bound request through HC machine/terminal using allow_once. Receipt was confirmed/ran; the native tool result for the same call ID independently contained the expected output. The stale request was rejected as changed. No sandbox configuration change or persistent permission grant was used.
- Both Agents and their directories were disposable and cleaned after the test. No existing user Agent received input.

Remaining acceptance: actual connection loss during native Answer/Approve key delivery. A proposed isolated TCP fault-injection execution was blocked before launch by the tool platform. The earlier RDR restart/recovery evidence and Herdr Tools lost-receipt regression remain valid, but neither constitutes this live interaction test. Do not claim physical or production network interruption was verified.

## Native interaction recovery regression follow-up (2026-12-14)

The normal automated test suites now cover the three interaction boundaries without manipulating a production connection:

- Before dispatch: inspection failure after taking the request claim sends zero keys. A newly inspected matching request can be attempted once after inspection recovers.
- After native dispatch: loss of a response for an Answer or an Approve does not erase the native result or permit a second submission. Confirmation depends on the exact native result.
- Multi-question Answer: one acknowledged step and one unconfirmed step preserve partial progress (steps_sent=1, steps_total=3). The remaining step is not sent, and a fresh client cannot repeat the claimed request.

Validation: TypeScript build and interaction tests (22/22) passed. Two existing RDR tests using real isolated TCP connections also passed: final output recovery after connection close and start acknowledgement loss with a single side effect.

These are component-level interaction fault fixtures plus separate real TCP process recovery tests. They do not establish real connection loss during an actual native Answer or Approve. The previously blocked live test was not rerun or routed through another executor. No production service or user Agent was changed.
