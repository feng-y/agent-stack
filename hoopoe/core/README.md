# Hoopoe TypeScript Core — Herdr observation slice

This is the first application-owned TypeScript module for Herdr observation, not a complete replacement for Chief Time's Python runtime. It imports `@feng-y/herdr-tools` directly from the same package artifact used by the RDR CLI. No second parser, subprocess wrapper for local reads, new HTTP listener, or task store.

- `HoopoeHerdr.handle`: attach to the authenticated target host's existing GET routes; global Viewer includes unadopted Agents and never receives the native send binding.
- `HoopoeHerdr.observeBound`: verify the logical member's HC identity against a native snapshot; return evidence or an explicit unavailable/unresolved/identity-changed state. Never infer task completion.
- Native delivery attribution, durable claims, scheduling, storage and permission policies remain in the application migration.

Build and test using the exact Herdr Tools tarball; the repository's `scripts/build-agent-release.sh` does this. Do not introduce a second application host. The current Python host's CLI compatibility remains until the target Core host actually replaces it. This module is available for the SuperAgent/Hoopoe migration branch to consume.

## Native host configuration

`hoopoe-core native-host <database> <config> [socket]` reads a private JSON file (`0600`) that names the Worker programs:

```json
{"claude": {"executable": "/absolute/path/claude"}, "codex": {"executable": "/absolute/path/codex", "args": []}}
```

`executable` must be the program itself, or a wrapper script that starts it with `exec`. The host records the pid and start time of this process. After a crash it treats a turn as over only when that process is gone. A wrapper that starts the program as a child hides it: the host can then settle a turn while the program still runs.

When the host dies, a running Claude turn gets 30 seconds to finish. `HOOPOE_CLAUDE_GRACE_MS` changes this limit.

## Background Web Push

`HoopoePush` owns subscriptions, VAPID keys, decision/accepted-completion event deduplication, grouped completion notices (two or more accepted Todos in a tick; same-Thread batches keep the Thread link, mixed batches open the workbench) and invalid-device cleanup. It consumes canonical task snapshots from the host, not HC `done` or raw Agent questions. Existing Python host uses the same packaged `hoopoe-push` command through a thin compatibility adapter until TS migration; no new listening service. A single host serializes writes. First subscription baselines existing events. Partial catalog reads preserve deduplication for unavailable Threads while healthy Threads continue sending. When a device subscribes during a partial read, the first successful read of an unavailable Thread establishes its baseline. Provider acceptance is not proof that a particular phone displayed a notification.

### Enable on the running host

Install the coordinated release into a new Node prefix. Set `CHIEF_PUSH_HELPER=/absolute/path/node_modules/.bin/hoopoe-push` for the current Web service (or have the command on its PATH). For phone access, configure an existing authorized HTTPS reverse proxy/tunnel to the loopback service, preserving Host, and set `CHIEF_WEB_ORIGIN=https://exact-hostname[:port]`. The server still binds to loopback, checks this exact Host and Origin, and requires the existing authenticated session. Do not expose the loopback service directly. No proxy or TLS configuration is created by this change.

Open the HTTPS Hoopoe page, add it to the home screen on iOS, and opt in using the workbench sidebar. Send a test notification, then close the page and trigger a disposable Thread decision/completion to verify background delivery and the Thread deep link. Notification payload contains only event kind and thread slug, not decision text or transcript. The service worker does not cache conversation data. State lives in the private goal catalog `.push/`; do not copy its keys or subscriptions into the repository. Turn off this device's subscription from the sidebar. The current host retains its existing authentication lifecycle (after host restart, reauthenticate when following a notification if needed).

The tests prove subscription/state/transport contracts with an injected sender and installed-package startup. Actual iPhone/Android provider delivery and deployed HTTPS access are separate real-environment checks; do not declare them passed from mocks.
