# RDC parity — validation results

Worker-owned evidence for the tasks in [`rdc-parity-plan.md`](rdc-parity-plan.md). The controller owns the plan and Taskbook status; this file only records what was run, on which artifact, and what it showed. Environment: Linux x86_64 container, Python 3.10.12. Tests run from `rdr/` with `PYTHONPATH=src`; the global venv carries an older `rdr` install, so without it imports resolve to the wrong package.

## T1 — Runtime parity

Reproduce: `cd rdr && PYTHONPATH=src python3 -m pytest -q` and `bash build.sh`.

| Obligation | Evidence | Result |
|---|---|---|
| Baseline before changes | `pytest -q` on 755226b | 82 passed |
| A1 old exec disconnect kills child | `test_old_exec_disconnect_still_kills_child` (transport abort, `/proc` group scan, zombies excluded) | pass |
| A1 old PTY attach/replay/shared attachment/resize/signal, revoke, transfer | the existing 82 tests, unchanged | pass |
| A1 wheel build + install smoke | `bash build.sh`: suite against the installed wheel, entry points, managed start/status/stop, token-less status | pass |
| A2 async compiler-like stdout+stderr, disconnect, fresh client list/get/read, exit | `test_fresh_client_reads_final_output_after_disconnect` (stdout exact; stderr suffix-exact because `bash -lc` profiles may print notices) | pass |
| A2 ACK loss, same id twice = one side effect, mismatch = conflict | `test_start_ack_loss_is_recovered_by_id_without_second_side_effect` (raw socket drops the ACK; marker file has one line) | pass |
| A2 restart not falsely recovered | `test_restart_reports_new_epoch_and_not_found` (`not_found`, `epoch_mismatch`, old group gone) | pass |
| A2 stale epoch cannot write/cancel a reused id | `test_stale_epoch_cannot_write_or_cancel_a_reused_id` | pass |
| A3 python REPL + gdb on one PTY, two cursors, partial disconnect, reattach | `test_python_pty_independent_readers_and_reattach`, `test_gdb_pty_survives_reconnect` | pass |
| A3 slow reader cannot block producer | `test_stalled_attachment_does_not_block_terminal` (8 MB flood, stalled raw attachment; terminal exits, history ≤ 256 KiB, stalled client later sees `truncated` then exit) | pass |
| A3 no leaks on cancel/revoke/shutdown | `test_cancel_kills_whole_process_group`, `test_cancel_kills_members_that_ignore_sigterm_after_leader_exits`, `test_revoke_ends_processes_and_terminals`, `test_shutdown_ends_processes` | pass |
| A4 bounded memory, caps, TTL, active limit | `test_history_and_record_limits_are_enforced`, `OutputHistoryTest` | pass |
| A4 exact bytes, exit after drain, independent re-read, invalid cursors | `test_cursor_reads_are_exact_and_validated` | pass |
| Mixed versions | `test_old_client_frames_work_on_new_server`, `test_new_client_reports_unsupported_on_old_server` | pass |
| Cross-process CLI (independent `rdr` processes, temporary local server) | run by the controller: start/list/read/get/re-read, stdout exact, stderr byte-identical, exit code 4; the same flow also run against RDC | pass (controller) |
| Limits configurable by flag/env, explicit budget | `test_limit_flags_and_env`; `rdr-server --help` "output memory limits"; startup line prints the worst case (224 MiB by default) | pass |
| `RDRClient.close()` with pending exec | `test_close_fails_pending_exec_instead_of_hanging` | pass |

### Defect fixed during closure (controller P0)

`terminate_process_group` polled the leader with `kill(pid, 0)`. When the leader exited on SIGTERM, it returned early, so group members that ignore SIGTERM survived a `cancelled` record. It now polls the group with `killpg(pgid, 0)` and escalates TERM → KILL, then waits a bounded time for ESRCH. Linux and BSD/macOS do not reuse a number while it still names a live process group, and signalling stops at the first ESRCH. The regression test fails when the old function is swapped back in at runtime; the one child that run leaked was killed afterwards.

### Known T1 limits

- A record whose leader exited normally while a detached group member still holds the pipes stays `running` until cancelled. `cancel` on a finished record never signals, to avoid stale-PID signalling.
- Idempotent start holds only while the record is retained (count/TTL).
- Old live attachments that fall more than one history behind get a gap, marked `truncated`; old clients ignore the marker.

## T2 — Tool parity (optional MCP adapter)

Reproduce: `pip install mcp>=1.26,<2` into any venv, then `cd rdr && PYTHONPATH=src python -m pytest -q tests/test_mcp.py`; `bash build.sh` runs the same test against `wheel[mcp]`.

| Obligation | Evidence | Result |
|---|---|---|
| A5 fresh MCP client, real stdio transport | `tests/test_mcp.py`: the official SDK `stdio_client` spawns `python -m rdr.mcp_adapter` as a subprocess against a real local runtime | pass |
| A5 file write/append/read/edit/refused edit/info/move/list | `test_fresh_client_edits_searches_and_resumes_process` (refused edit leaves the file byte-identical) | pass |
| A5 file search, paged | same test: `start_search` content search runs as a runtime process; pages via `get_more_search_results` until `finished` | pass |
| A5 start/read/cancel process, resume work | same test: `force_terminate` → `cancelled`; a second adapter process + MCP session reads `mcp-build` to EOF and sees `exited`/3 | pass |
| A5 inspect devices, offline vs online | `test_interactive_stdin_and_error_categories`: `list_devices` online/ready, unreachable device reported offline | pass |
| A5 interactive stdin | same test: `interact_with_process` against `cat` echoes, then `close_process_stdin` | pass |
| Error categories distinguish offline/not_found/exit | `[offline]`, `[not_found]` (unknown id and unknown device), `[exit]` (refused edit) asserted | pass |
| Usage/recent calls without content | same test asserts per-tool counts and that recent entries have `elapsed_ms` and no content | pass |
| A5 old client/new server, new client/old server | T1 mixed-version tests, unchanged | pass |
| A5 one wheel, MCP dependency separate | `build.sh`: core venv suite 104 passed + 2 skipped (no mcp), `rdr-mcp` without the extra exits with the install hint; `wheel[mcp]` venv runs `tests/test_mcp.py` 2 passed; the wheel check asserts `fs_helper`, `mcp_tools`, `mcp_adapter` are packaged | pass |

Notes:
- The MCP test spawns the adapter with `PYTHONPATH=src`, so in the `wheel[mcp]` venv the adapter code comes from the source tree and its dependencies from the wheel install. The core venv checks the installed `rdr-mcp` entry point.
- SDK pinned `mcp>=1.26,<2`: 2.x renames FastMCP APIs.
- No document (PDF/Office) conversion; the README states the boundary.

## T3 — Remote access (relay + gateway)

Reproduce: `cd rdr && PYTHONPATH=src python3 -m pytest -q tests/test_gateway.py` (needs the `[mcp]` extra and `openssl`); `bash build.sh` runs it against `wheel[mcp]`.

Topology under test, all real processes on loopback: two `python -m rdr.server` runtimes (devices `a`, `b`, distinct tokens and epochs), one `python -m rdr.relay` per device dialing `python -m rdr.gateway serve` over TLS (self-signed CA from `openssl`, hostname verified), a local OIDC issuer (discovery + JWKS, RS256), and the official MCP `streamablehttp_client` with issuer-signed JWTs.

| Obligation | Evidence (`tests/test_gateway.py`) | Result |
|---|---|---|
| A6 outbound authenticated channel, two devices | both devices `online`/`ready` with aliases and distinct epochs | pass |
| A6 cross-device routing isolation | process `iso` on `a` → `b` answers `[not_found]` and does not list it | pass |
| A6 scope isolation | token with `rdr:device:a` sees only `a` in `list_devices`/`get_config`; calls to `b` → `[denied]` | pass |
| A6 presence vs readiness | runtime `b` stopped: `online=true, ready=false`, calls `[offline]`; runtime restarted on the same port → ready, empty process list (new epoch) | pass |
| A6 reconnect | agent `a` SIGKILLed → offline + `[offline]`; restarted → ready; earlier output re-read | pass |
| A6 gateway restart, ambiguous start, late result | `late` started, gateway restarted on the same ports, agents reconnect unaided; same-id `start_process` returns the existing record; output read to EOF, `exited`/7; marker file has one line | pass |
| A6 device revocation | `device revoke b` → agent exits 3, `b` shows `revoked`, calls `[denied]`; a restarted agent with the old token exits 3 | pass |
| Bulk data through the relay | 300 KB `write_file` (atomic upload) and `read_file` round trip on `b` | pass |
| OAuth resource server | no bearer → 401 with `resource_metadata`; wrong audience, expired, foreign-key JWTs → 401 | pass |
| No plaintext agent port | plaintext hello on the agent port gets no welcome | pass |
| No plaintext public MCP port by default | `--http-listen 0.0.0.0:0` without TLS refuses to start | pass |
| Wrong device token | agent denied, exits 3 instead of retrying | pass |
| Logs carry no secrets | all gateway/agent/runtime logs scanned for both device tokens and both runtime tokens | pass |
| Tests can fail | mutation: authorizer always allows → scope assertion fails; registry watcher disabled → revoked agent keeps running, test fails | confirmed |

Defects found and fixed while building T3 (in `mcp_tools.classify`): `PermissionError` is an `OSError`, so denied calls were reported `[offline]`; on Python ≥ 3.11 `asyncio.TimeoutError` is the builtin `TimeoutError`, also an `OSError`, so timeouts were reported `[offline]` too. The check order now puts both first.

Gaps, stated rather than claimed:
- No real cloud client outside a NAT was used; every hop is loopback on one Linux host. The relay only dials out, so NAT traversal needs no inbound port on the device, but this was not exercised across a real NAT.
- No Keycloak/Dex/Auth0 instance was available (no Docker on this host). The gateway uses standard OIDC discovery + JWKS via PyJWT and was tested against a local issuer that serves the same documents. A run against a real provider is still owed.
- JWT access ends at expiry; there is no token introspection or per-subject deny list.
- One RDR client connection per device is shared by all MCP sessions on the gateway; per-session channel fairness is not enforced beyond TCP backpressure.

## T4 — Product parity (platforms, observability, device operations)

Reproduce: `cd rdr && PYTHONPATH=src python3 -m pytest -q tests/test_platform.py`; the import check below; `.github/workflows/rdr-platforms.yml` for macOS/Windows.

| Obligation | Evidence | Result |
|---|---|---|
| Linux | dev suite 117 passed; `build.sh` (0.7.0): core wheel venv 110 passed + 7 skipped, `wheel[mcp]` venv full suite 117 passed (after self-review fixes) | pass |
| Portable process smoke | `tests/test_platform.py`: commands quoted for the platform shell from `sys.executable`; stdout/stderr/exit 4; cancel kills a grandchild (POSIX `kill 0`, Windows `tasklist`) | pass on Linux |
| Modules import without POSIX-only modules | `fcntl, termios, pty, resource, pwd, grp, tty` set to `None` in `sys.modules`, every `rdr.*` module imported: no failures (`config.py` imported `fcntl` at top level before) | pass (simulated) |
| Windows runtime backend | `process.spawn_shell`: `create_subprocess_shell` (`%COMSPEC% /c`) + `CREATE_NEW_PROCESS_GROUP`; `terminate_process_group`: `taskkill /T /F /PID` | implemented; the `windows-latest` CI job runs it against the installed package and passes |
| Windows PTY | `terminal._ConPty` (superseded the earlier explicit-error placeholder): pywinpty `winpty.PTY` with `Backend.ConPTY` under the same `TerminalHandle`; `tests/test_conpty_contract.py` drives the real handle through a stand-in of the pywinpty 3.1.2 `PTY` API on a real POSIX PTY (backend, cmdline, NUL-terminated env, `set_size(cols, rows)`, split UTF-8 input, Ctrl-C, exit 5, close); two mutations (swapped `set_size` args, non-incremental decode) each fail it; `test_platform.test_terminal_lifecycle` is the real Windows check | implemented; contract pass on Linux; the real Windows check passes in the `windows-latest` CI job |
| macOS | POSIX runtime path; `deploy._is_rdr_server` and the test group scan fall back to `ps` when `/proc` is absent (the `ps` branch runs on macOS in CI) | passes the full suite on `macos-latest` (py3.10 and 3.12) |
| CI matrix | `rdr-platforms.yml`: ubuntu/macos × py3.10/3.12 full suite; windows py3.12 import check + `test_platform.py` | all five jobs pass on `fe9d28f`; earlier runs exposed the defects fixed in `3b0a439`–`fe9d28f` (below) |
| Observability | per call: tool, device, ok/category, `elapsed_ms`, `bytes`, `first_output_ms`; counters per tool/failure; per-device reconnects and relay sessions; gateway/relay lifecycle JSON events; no tokens or file contents (T2 test asserts no content in recent calls; T3 test scans logs for all tokens) | pass |
| Device visibility and revocation without UI | `rdr-gateway device add/list/revoke` (registry), `list_devices` (live presence/readiness/epoch/identity/channels), revocation effective within one poll | pass (T3 test) |

Not done in T4: document/PDF facades (use `start_process` with the converter on the device; stated in the README), RDC-vs-RDR performance comparison (no measurement, no claim).

## Build proof and version (controller follow-up)

- `build.sh` unsets `PYTHONPATH` and exports `RDR_EXPECT_INSTALLED=1`. `tests/conftest.py` then aborts the session unless `rdr` resolves inside the venv's `site-packages` (checked: with `PYTHONPATH=src` it exits with "rdr imported from …/src/rdr/__init__.py, not from the venv under test").
- Earlier T2/T3 build evidence ran MCP/gateway children with `PYTHONPATH=src`, so those children did not prove the wheel. Now children get the test process's own package root, and `test_mcp`/`test_gateway` assert `get_config().rdr_package` equals the test process's `rdr` directory. In `build.sh` that is the `[mcp]` venv's `site-packages/rdr`, printed in the log.
- `wheel[mcp]` venv runs the full suite (113 passed); the wheel metadata carries `pywinpty<4,>=3.1.2; sys_platform == "win32" and extra == "windows"`.
- Version 0.6.0 → 0.7.0, following the repo's `rdr: bump … baseline` convention (`e49d9ef`). Wire protocol stays 1; new behavior is advertised by capabilities.
- Also fixed: relay hello/control frames are read with a zero payload cap (a peer could otherwise send 64 MiB frames before or after auth), and `get_usage_stats` hides reconnect counters for devices outside the caller's scope.

## Self-review fixes

An implementer self-review of `0460437` found the defects below. Each fix has a test; for each, the fix was reverted in a copy of `src` and the named test re-run against it (mutation check).

| Defect | Fix | Test (mutation result) |
|---|---|---|
| A search stopped by `stop_search`, revoke or a helper that never started had no summary line, so `finished` stayed false and polling clients looped forever | `finished` is also set at output EOF; a partial last line is consumed at EOF | `test_mcp::test_stopped_search_finishes_and_pages_keep_characters_whole` (fails when reverted) |
| An output page cut inside a UTF-8 character showed replacement characters on both pages | a page that is not at EOF ends before a split character; `next` points at it | same test, 3-byte page of `éé` (fails when reverted) |
| `tools.epochs` grew by one entry per search/process for the adapter's lifetime | bounded to 10,000, oldest evicted (an evicted id reads without epoch check) | `test_mcp::test_epoch_bindings_are_bounded` (fails when reverted) |
| An exited ConPTY terminal kept its pseudo console (conhost) while archived | `_ConPty.wait` cancels a blocked read and drops the `PTY` after reading the exit status | `test_conpty_contract` asserts `device.pty is None` (fails when reverted) |
| `resize`/`send_signal` on an exited terminal reached a closed PTY fd (POSIX, pre-existing) or a pid that may be reused | both raise `terminal is closed` | `test_conpty_contract` (fails when reverted) |
| `_ConPty.send_signal` created the terminate task without keeping a reference | the task is kept on the backend; a repeat signal does not start another | not observable deterministically (GC timing); code review only |
| A relay client whose channel ended (runtime restart) was replaced without being closed: its half-open channel leaked and `channels` over-counted | the stale client is dropped before redial; `channels` counts open writers; close tasks are kept referenced | `test_gateway` asserts `channels == 1` after the runtime-b restart (fails when reverted) |
| A relay configured with a slower heartbeat than the gateway flapped offline/online | `relay.welcome` carries the gateway heartbeat; the agent beats at the smaller interval | `test_gateway` runs agents at `--heartbeat 30` against a 0.5 s gateway and asserts `relay_sessions == 1` after 2 s (fails when reverted) |
| A broken registry file logged `gateway.registry_error` on every poll | logged once per file version | `test_gateway::RegistryTest` (fails when reverted) |
| Unauthenticated agent-port connections were unbounded in number | at most 64 connections waiting for hello; TLS handshake limited to 10 s | `test_gateway::RegistryTest::test_unauthenticated_connections_are_capped` (fails when reverted) |
| `write_file` append left `.rdr-append-*` behind when the helper never ran | best-effort `rm -f` of the staged file, original error kept | no test (needs a device without a working Python) |
| `list_devices` waited on offline direct devices one after another | statuses gathered concurrently | no test |

Evidence at 0.7.0 (self-review pass): dev suite 117 passed; `bash build.sh` rc=0, core wheel venv 110 passed + 7 skipped, `wheel[mcp]` venv full suite 117 passed from `site-packages`.

The NAT run then found the relay-client-on-a-replaced-link hang; with that fix the version is **0.7.1**: dev suite 118 passed; `bash build.sh` rc=0 (`version: 0.7.1`): core wheel venv 110 passed + 11 skipped (Keycloak and NAT tests need their environment), `wheel[mcp]` venv imports `…/mcp-venv/lib/python3.10/site-packages/rdr/__init__.py`, full suite 118 passed. 0.7.0 was never pushed or deployed, but a 0.7.0 wheel exists locally, so the bug fix moves the version rather than reusing the number.

## Python 3.12 standalone

The platform CI's two 3.12 jobs were cancelled at the 15-minute job cap, so the suite was reproduced locally on python-build-standalone 3.12.11 (checksum-verified download; the suite runs from `src`, as the platform jobs do). Two independent defects kept it from passing:

| Defect | Root cause | Fix | Evidence |
|---|---|---|---|
| Every PTY terminal failed | this build's `os.posix_spawn` raises `NotImplementedError: posix_spawn: setsid unavailable on this platform` for `setsid=True` (compiled against a spawn.h without `POSIX_SPAWN_SETSID`) | `_PosixPty._spawn_through_helper`: spawn a fresh interpreter that calls `setsid()`, opens the slave as its controlling terminal and execs the shell; the slave is passed through file actions so the master never has zero slave holders, and the helper reports `setsid` through a pipe so the returned pid is already a process-group leader | `PtySetsidFallbackTest` forces the fallback on every POSIX platform and asserts a real `/dev` tty, `pgid == sid ==` foreground pid, default SIGPIPE (the pipeline prints no `Broken pipe`), and that close kills and reaps the group; a second test fails the helper and asserts closed fds and no zombie. Each assertion was mutation-checked: removing the signal reset, the ready-byte wait or the failure cleanup makes the named test fail. Dev suite 120 passed on 3.12.11 and on 3.10 |
| `test_new_client_reports_unsupported_on_old_server` hung | asyncio 3.12 `Server.wait_closed()` waits for open connections; the stand-in old-server handler returned without closing its writer | the handler closes its writer in `finally` | that test passes on 3.12 and 3.10 |

The first fallback attempt showed why both handshakes are needed: without the slave held via file actions, the master read `EIO` before the helper opened the slave and `_PosixPty.readable` stopped reading (gdb wrote its prompt to nobody); without the ready-byte handshake, `terminate_process_group` could call `killpg(pid)` before the helper ran `setsid`, get `ESRCH`, and leave `sleep 30` running until the executor thread's `waitpid` returned 30 s later.

An independent reviewer of the first version found one blocking problem — the test used `ps -o sid`, which macOS `ps` does not have; the test now reports the ids from the child's own interpreter — and three defects fixed here: SIGPIPE stayed ignored in the exec'd shell on the fallback path; a failed fallback spawn leaked fds and an unreaped child; and `select.select` would fail once the ready fd reached `FD_SETSIZE` (now `selectors`). The helper runs with `-I`, so client-supplied `PYTHONHOME`/`PYTHONPATH` cannot break its startup.

The full platform matrix then passed on `fe9d28f` (ubuntu 3.10/3.12, macOS 3.10/3.12 on macos-26-arm64, Windows 3.12). Earlier matrix runs exposed two more test defects, fixed in the same commit: the ConPTY contract test polled from cursor 0, so `OutputHistory.wait()` returned the existing history at once and its "100 × 0.1 s" budget was milliseconds; on a loaded macOS runner the shell had not yet echoed the input line. Its reader now moves the cursor per read, so each read waits and the budget is wall-clock time. The fallback-failure test spawned `/bin/true`, which macOS does not have; it now spawns the running interpreter with `-I -c "raise SystemExit(0)"`.

## Local external-environment evidence (0.7.1)

Two environments that the earlier pass could not run were built locally; neither needs a cloud account.

**NAT, no host privileges.** `validation/e2e/nat_netns.py` re-executes itself in a user + network + mount namespace (this host's container lacks `CAP_NET_ADMIN`, but an unprivileged user namespace grants it), then builds: `pub` (gateway at 198.51.100.10, MCP client), two NAT routers with their own public /24s, and two devices on identical private addresses (`192.168.50.2`) with the same runtime port. Each router masquerades outbound and its forward chain accepts only established flows, so no inbound connection reaches a device. The script runs the real `rdr-gateway`, `rdr-relay`, `rdr-server` and MCP client. Checks and results (last run: all pass, `nat e2e ok`):

| Check | Result |
|---|---|
| `pub` cannot connect to `192.168.50.2:19090` | `Network is unreachable` / no route |
| Both devices online and ready through their NATs | a from `10.200.1.2`, b from `10.200.2.2` |
| Routing by device id with identical private addresses | a runs command seeing `192.168.50.2` as `a`, b as `b` |
| NAT rebind (nat-a takes `10.200.1.3`, old conntrack flows die) | relay reconnects from the new address, `relay_sessions[a] = 2`, b unchanged at 1 |
| A process started before the rebind | output `before\nafter\n` read completely after reconnect |

This run found a real gateway defect: after a control session was replaced, a relay client dialed on the old session stayed registered and looked `connected`, so a tool call against it never returned (the NAT rebind reproduced the hang). Fixed by binding each client to the control link it was dialed on and closing it when that link ends; regression test `test_gateway.RegistryTest::test_client_dialed_on_a_replaced_link_is_not_reused` (fails when the condition is reverted).

**Real OAuth provider: Keycloak.** `tests/test_gateway_keycloak.py` is opt-in (`RDR_KEYCLOAK_URL`, `RDR_KEYCLOAK_ADMIN_PASSWORD`). It provisions a throwaway realm through the Keycloak admin API (client scopes `rdr:device:*` / `rdr:device:a`, an audience mapper, three confidential clients), issues tokens with the client-credentials grant, and reruns the full two-device gateway scenario (routing isolation, readiness, runtime restart, reconnect, revoke, scope isolation, no tokens or contents in logs) against Keycloak's discovery document and JWKS. Run against Keycloak 24.0.5 (keycloak-24.0.5.tar.gz, sha1 verified) on loopback, Java 17: 2 passed, 1 skipped. Additional check: a token with the wrong audience and a token with a tampered signature are rejected with 401; the real token is accepted and its claims carry the Keycloak issuer and `rdr:device:*`.

Evidence logs: `/tmp/rdr-evidence/build-071.log`; NAT output is printed by the script.

## RDC comparison (A4, measured)

`validation/e2e/rdc_cmp.py` runs the same three tasks against DesktopCommanderMCP (RDC, pinned upstream `d8a8b11`, the commit the taskbook names) and RDR, both as real MCP stdio servers on this host, with the official MCP Python client. One run, loopback; order-of-magnitude only.

| Task | RDR | RDC | Both correct |
|---|---|---|---|
| 200,000 stdout lines read to completion (RDR byte cursor: 2 calls; RDC line pages: 20 calls) | 0.70 s | 2.04 s | yes (200,000 lines, last `200000`) |
| content search, 2,000 files, 20 hits, read to completion | 0.57 s | 0.22 s | yes (20) |
| one 500-line file, single `read_file` | 0.49 s | 0.03 s | yes |
| MCP server peak RSS (VmHWM) | 58 MB (Python adapter) | 195 MB (Node) | — |

The taskbook forbids a performance-win claim without measurement; this is the measurement, and it does not support a general claim: RDR is faster reading large streams by cursor, slower at single file reads because each read runs a fresh helper process, and its adapter uses about a third of the RSS. Semantics differ too (RDR reads are resumable from any cursor; RDC pages consume output), so the numbers compare user-visible completion time, not equivalent internals. The harness is not part of CI; RDC's checkout and build are not vendored.

## Environment gaps (not blocking the code)

| Gap | What exists | What is still owed |
|---|---|---|
| External NAT / cloud client | network-namespace NAT E2E with two devices on identical private addresses, masquerade, forward drop, NAT rebind and reconnect (`validation/e2e/nat_netns.py`) | a run with the gateway on a public host and devices behind a real internet NAT |
| Real OAuth provider | Keycloak 24.0.5 E2E (`tests/test_gateway_keycloak.py`, opt-in) plus a local standards issuer in the default suite | a run against the production IdP (Entra/Okta/company Keycloak) |
| Windows | process backend, ConPTY terminal backend, CI job on the installed `[mcp,windows]` package | the CI job passes on `windows-latest`; a physical managed Windows device with real workloads was not used |
| macOS | POSIX path, `ps` fallbacks, CI job | the CI job passes on `macos-latest`; a physical macOS host was not used |
