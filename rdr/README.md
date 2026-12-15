# RDR — Remote Diagnostic Runtime

RDR is a small remote runtime for system diagnosis when SSH is unavailable or should not be part of the diagnostic path.

The AI agent, source code, and diagnostic reasoning stay in the development environment. The remote side only exposes local-like runtime primitives: shell execution, stateful PTY sessions, file transfer, and runtime identity. Existing Linux tools such as `perf`, `gdb`, `pidstat`, `rg`, `/proc`, cgroup files, and service logs remain the diagnostic interface.

Current release: **RDR 1.0.0**, Python **3.10+**, Linux and macOS.

The 1.0 release freezes the Agent-native execution surface delivered in 0.8.0 (PR #193). It retains protocol version 1 and the existing CLI, SDK, MCP, and Relay contracts. Search performance tuning remains a follow-up; no new execution implementation is introduced in 1.0.

Build the wheel with `bash rdr/build.sh`. Install the same wheel on the device and client; use the optional `[mcp]` extra for the adapter/gateway and `[system]` for OS process observation on the device. See [GUIDE.md](GUIDE.md) for install and upgrade instructions.

For the executable install/use path, start with [`GUIDE.md`](GUIDE.md). For longer-running deployment, failure isolation, token rotation, and log/perf/core/OOM workflows, see [`DEPLOYMENT.md`](DEPLOYMENT.md).

## Goal

RDR targets **Local Parity**:

> If an engineer or local agent can investigate a runtime through a terminal, the same workflow should remain usable remotely through RDR.

RDR intentionally does not add domain-specific `perf`, log, OOM, core-dump, or metrics APIs. It provides the remote execution substrate and keeps diagnostic logic outside the server.

## Runtime primitives

The current protocol provides:

- token-authenticated persistent TCP connections
- one-shot shell execution with stdout/stderr streaming, timeout, and cancellation
- interactive PTY with input/output, resize, and signals
- runtime-owned stateful terminals that survive transport disconnect and can be reattached
- configurable simultaneous attachments per stateful terminal, default `2`
- bounded replay of output produced while a terminal has no active attachments
- runtime-owned non-PTY processes (`process.*`) that survive client disconnect, with idempotent start by execution id, separate stdout/stderr, optional stdin, cancel, timeout and a retained exit result
- terminal and process discovery (`list`/`get`) and independent byte-cursor reads of bounded output history (`terminal.read`, `process.read`)
- capability negotiation: `ready.capabilities`, `ready.epoch` and `ready.limits`; protocol stays `1`
- file upload/download with integrity verification and atomic commit
- safe resumable download using range requests and prefix verification
- runtime identity

The protocol uses framed messages: a JSON header plus an optional binary payload.

## Stateless vs stateful work

RDR has two execution shapes.

Stateless operations finish inside one request/connection lifecycle:

```text
identity
exec
get
put
```

Stateful operations keep remote process state across many interactions:

```text
shell
gdb / lldb
python REPL
top / perf report
other interactive tools
```

For stateful work, the terminal process belongs to the **RDR runtime**, not to the TCP connection. Connections attach to that terminal.

```text
Agent connection A ----\
                       > RDR terminal: debug-1 ----> gdb / shell / REPL
Human connection B ----/
```

A transport disconnect detaches only that connection and does not terminate the terminal process. `terminal.close`, remote process exit, token revocation, or RDR server shutdown terminates/cleans the runtime state.

A third shape sits between them: a **runtime-owned process** for long non-interactive work such as a build. `rdr exec` keeps its contract (the child dies with the connection); `rdr process` does not:

```bash
rdr process start HOST:19090 'make -j8' --id build-1   # prints the JSON record
rdr process list HOST:19090                            # rediscover without local context
rdr process read HOST:19090 build-1 --follow           # raw stdout; exits with the remote exit code
rdr process read HOST:19090 build-1 --stream stderr --cursor 0 --json
rdr process cancel HOST:19090 build-1                  # kills the process group
rdr terminal list HOST:19090                           # running and finished PTYs
rdr terminal read HOST:19090 core-debug --cursor 0     # does not attach or consume replay
```

Reads take a byte cursor per stream and return `start`, `next`, `earliest`, `latest`, `truncated`, `eof` and the state. Readers never consume each other's output. When older bytes were evicted, `start > cursor` and `truncated` is set. The final state appears only after both streams are drained. If `start` loses its response, query the same id; a repeated `start` with the same id and arguments reuses the record while it is retained, and different arguments return `conflict`. A server restart loses all records: clients see a new `epoch` and `not_found`, never a recovered result.

Resource bounds (defaults; `rdr-server --help` lists the flags and `RDR_*` env vars, which `rdr server start` passes through): 1 MiB history per process stream, 4 MiB per terminal (also the detached replay cap), 16 active processes, 32 live terminals, 16 retained finished records with 1 h TTL, and at most 1 MiB per read. The worst case is 224 MiB and is printed at startup and in `ready.limits.worst_case_output_bytes`; memory is used only as output arrives. On low-memory hosts, set for example `RDR_TERMINAL_HISTORY_BYTES=1M RDR_MAX_TERMINALS=8`. A slow or stalled attachment no longer holds back terminal output: it receives frames marked `truncated` when it falls behind the history.

## Build

```bash
bash rdr/build.sh
```

The build script:

- builds wheel + sdist into `rdr/dist/`
- installs the wheel into a fresh venv
- runs the test suite against the installed wheel
- checks CLI entry points
- runs managed-server E2E for configured-token and tokenless startup
- prints copy-paste next steps for server and client installation

Server and Client should normally install the **same wheel**.

## Quick start

### Server

```bash
python3 -m venv /opt/rdr/venv
/opt/rdr/venv/bin/pip install /path/to/rdr_runtime-*.whl
export PATH="/opt/rdr/venv/bin:$PATH"

rdr server start --token <token>
rdr server status
```

A server can also start without a token:

```bash
rdr server start
```

The process and listener remain up, but authentication returns:

```text
server token not configured
```

until an effective token is configured.

Stateful terminals allow **2 simultaneous attachments by default**. Configure the server-wide limit with:

```bash
RDR_TERMINAL_MAX_ATTACHMENTS=1 rdr server start --token <token>
```

or, for a foreground server:

```bash
rdr-server --host 0.0.0.0 --port 19090 --terminal-max-attachments 4
```

Use `1` when exclusive terminal control is required. The limit is server-wide and applies to every newly created terminal.

For hosts already managed by `systemd`, `supervisor`, or a container runtime, run the foreground server directly:

```bash
rdr-server --host 0.0.0.0 --port 19090
```

### Client

```bash
python3 -m venv ~/.local/share/rdr/venv
~/.local/share/rdr/venv/bin/pip install /path/to/rdr_runtime-*.whl
export PATH="$HOME/.local/share/rdr/venv/bin:$PATH"

export RDR_TOKEN=<token>
rdr identity HOST:19090
```

Then verify the main paths:

```bash
rdr exec HOST:19090 'uname -a; uptime'
rdr get HOST:19090:/etc/hostname ./hostname
rdr put ./inspect.py HOST:19090:/tmp/inspect.py
rdr connect HOST:19090
```

## Stateful terminal / reconnect

Create a terminal with a stable id when the work is expected to be stateful:

```bash
rdr connect HOST:19090 --terminal-id core-debug
```

The CLI prints the terminal id before entering raw terminal mode. If the transport/client disappears while the remote process is still alive, reconnect with:

```bash
rdr connect HOST:19090 --attach core-debug
```

The same PTY/process continues; GDB thread/frame state, shell variables, REPL state, and similar process-local state remain intact.

By default, up to **2** connections may be attached to the same terminal. Live terminal output is broadcast to all attached connections. Input from every attachment is serialized into the same PTY, so Agent + human collaboration works naturally; configure the limit to `1` when concurrent control is undesirable.

When the terminal has **zero active attachments**, RDR keeps a bounded **4 MiB** output replay buffer. The first returning attachment receives that retained output before live output continues. If more output was produced than fits in the buffer, the client exposes `replay_truncated=True` and the CLI prints a warning. If another attachment remained active throughout the disconnect, the terminal was never detached and no catch-up replay is retained for the returning viewer.

V1 uses the server token set as the trust boundary; there is no per-terminal ACL.

Programmatic use:

```python
terminal = await client.open_terminal(
    command="gdb /path/server /path/core",
    terminal_id="core-debug",
)
await terminal.write(b"info threads\n")

# Preserve the remote process while ending this attachment.
await terminal.detach()

# Later, through a new RDRClient connection:
terminal = await client.attach_terminal("core-debug")
await terminal.write(b"thread 17\n")
```

`terminal.close()` is different from detach: close terminates the remote PTY/process for every attachment.

## Token model

Access config contains only tokens:

```json
{
  "tokens": ["token-a", "token-b"]
}
```

`enabled` has **no runtime meaning** and is ignored if it appears in historical files.

Server effective tokens are the union of:

```text
local config tokens
UNION global config tokens
UNION startup/static RDR_TOKEN
```

Important consequences:

- missing token configuration does not prevent the server from starting
- an empty effective token set rejects all authentication
- clearing one token source does not remove tokens supplied by another source
- file token changes are watched and applied without restarting the server
- startup `RDR_TOKEN` is static for that process and requires restart to change
- token revocation terminates active and detached stateful terminals to preserve the access boundary

Client token resolution is:

```text
RDR_TOKEN > first token in client access config
```

Authentication failures are intentionally distinct:

- client has no usable local token/config → local client configuration error
- server has no effective token → `server token not configured`
- server has tokens but the client token does not match → `invalid token`

## File transfer

### Download

```bash
rdr get HOST:19090:/remote/large-file ./large-file
```

Downloads use a stable `.<name>.rdr-part` file. On retry:

1. the client proposes the existing part length as the resume offset;
2. the server hashes the remote prefix `[0:offset]`;
3. the client compares that checksum with the local part;
4. only a matching prefix is trusted;
5. the new range is independently checksummed;
6. final size is verified before `fsync + atomic rename`.

A corrupt, stale, or oversized part automatically falls back to a full download. When talking to an older server without safe range metadata, the new client also falls back to a full download.

### Upload

```bash
rdr put ./local-file HOST:19090:/remote/file
```

Upload sends the declared size and full MD5. The server writes into a temporary file, verifies size + checksum, calls `fsync`, then atomically replaces the destination.

Upload resume is not implemented; retry the full `rdr put` after failure.

## MCP adapter (optional)

`rdr-mcp` is a stdio MCP server built on the official MCP Python SDK. It is an optional extra; the core runtime and CLI keep zero dependencies.

```bash
pip install 'rdr-runtime[mcp]'
RDR_TOKEN=... rdr-mcp --device lab=10.0.0.5:7070 --device gpu=10.0.0.6:7070
# or: rdr-mcp --devices-file devices.json   # {"lab": {"endpoint": "...", "access_config": "..."}}
```

Process records expose `execution_id`, `epoch`, state, stream cursors, exit code and signal. A fresh MCP client can recover a record with `get_process` or `list_processes`. Pass the observed epoch when sending input, closing stdin or cancelling. For compatibility, an adapter can supply an epoch it previously observed for an id. If no binding is available, mutations require an explicit epoch. A lost start reply is ambiguous. Look up the original id and epoch before retrying. An identical start is idempotent while the original record is retained in that epoch.

`create_terminal` starts a PTY without a streaming attachment. Use `get_terminal` or `list_terminals` to recover its epoch and instance. Pass both to `write_terminal`, `resize_terminal`, `signal_terminal` and `close_terminal`. `read_terminal_output` returns a byte cursor and keeps the output available for other readers. The SDK's `open_terminal` and `attach_terminal` and POSIX `rdr connect --attach` provide live streaming and replay. These callers can detach without stopping the PTY.

Native filesystem tools share `fs.v1` with the SDK and the CLI.

```bash
rdr doctor HOST:19090
rdr fs read HOST:19090 /work/app.py --offset 100 --length 50
rdr fs read-many HOST:19090 /work/app.py /work/test_app.py
rdr fs search HOST:19090 /work symbol --content --id search-symbol
rdr process read HOST:19090 search-symbol --follow
rdr terminal create HOST:19090 debug --remote-command 'python -i'
rdr terminal get HOST:19090 debug
```

- `read_file` uses LF-delimited line offsets, supports negative offsets from EOF and preserves CRLF bytes. It returns UTF-8 text, a revision and a byte cursor. Continue with `next_cursor`, the same revision and no line offset. Keep the remaining line count client-side if you page a limited range. A byte budget can split a line but keeps UTF-8 characters whole. `replaced_invalid_utf8` reports replacement of invalid bytes. A NUL byte in the first 8 KiB marks a file as binary. Use `rdr get` to read exact bytes from ordinary files. The total line count is available for small reads and tail requests.
- `read_image` returns a PNG/JPEG/GIF/WebP file as an MCP `ImageContent` block, using the same authorized transfer as `rdr get`. It checks magic bytes, not the suffix, and refuses files above 8 MiB. `read_file` keeps its text and binary-metadata contract.
- Read pages determine EOF from actual bytes. For virtual files such as procfs and sysfs, `size` reports OS metadata. These files can regenerate data while keeping the same revision, so separate pages can contain bytes from different snapshots. Virtual files that lack byte seeks can be paged when the content is shorter than the initial 8 KiB probe.
- `get_file_info` returns metadata for all path types. Native stat inspects at most 1 MiB of regular-file content plus EOF lookahead for the line count. `lines_complete: true` means `lines` contains the complete LF count observed during that call. Binary files, files above the inspection budget, and files the Runtime lacks permission to read return `lines_complete: false` and omit `lines`. The Runtime does not open special files for metadata.
- Each read response has a byte budget of up to 1 MiB of source bytes. `read_multiple_files` shares the budget across up to 50 paths and returns per-file errors and cursors. Directory pages use traversal order. Use the cursor while the directory tree is unchanged.
- `write_file` verifies the declared size and SHA-256 before atomic replacement. Append copies the existing file into the replacement and preserves file mode. Inline writes and edited files are capped at 8 MiB. Edit arguments also fit within the 1 MiB protocol header. Use `rdr put` for large rewrites. `edit_block` checks the expected occurrence count. The Runtime serializes native filesystem mutations, and edit and append check for external changes before replacement. External writers can still race the final filesystem operation.
- `start_search` launches a Python worker by argv and uses the existing Runtime process record. Resume from `next_cursor` or cancel with the search id and epoch. An unfinished search can return an empty page with the same cursor while a record is pending. `truncated` reports a history gap or discarded invalid output. After a history gap, result parsing resumes after the first retained LF. A JSONL record beyond the 256 KiB page limit returns `[limit]`. The summary reports matches, the result limit and skipped files. A line above 1 MiB stops the scan of that file and increments `skipped`. A cancelled search can end without a summary.
- The Runtime admits up to four native filesystem and system process I/O calls at once. `[busy]` means you can retry after capacity frees up. A cancelled write or an interrupted transport can leave an ambiguous result. Inspect the file before retrying an append or an edit.
- An adapter falls back to the original helper only when the server lacks `fs.v1`. The fallback requires a POSIX runtime with Python and has the original one-shot read and batch limits. It rejects pagination and custom budgets. The `rdr fs` commands and the SDK's native file methods require `fs.v1`.

Install `rdr-runtime[system]` on the device for `list_system_processes` and `terminate_system_process`. The list exposes visible PIDs and creation times. Termination needs the observed PID, creation time and epoch. It signals a single OS process. Use `force_terminate` for a Runtime-owned process group. Linux uses a PID file descriptor when available. On other platforms psutil checks for PID reuse before signaling, and the OS still determines which signals are permitted.

Waiting is a client hint: `wait_seconds` bounds how long a call blocks for new output, and the reply always carries the next cursor. Prompt detection is not used as process state.

Tool errors start with a category: `[offline]`, `[timeout]`, `[exit]`, `[unsupported]`, `[stale]`, `[not_found]`, `[conflict]`, `[invalid]`, `[limit]`, `[busy]`, `[denied]`, `[integrity]`, `[io]`, `[internal]`. `get_usage_stats` and `get_recent_tool_calls` report calls, failures, reconnects, elapsed time, first-output time and byte counts; they never record tokens or file contents.

The Gateway logs one `gateway.http` event per MCP HTTP request: `request_id`, method, path, status, bounded JSON-RPC method names (`tools/call:<name>`), `rpc_state` (`body`, `unknown`, or `empty`), `tools_count` on `tools/list`, elapsed time, and user agent. It never records headers, bodies, arguments, or results. The method is read from a bounded request prefix before the app runs, so a 401 rejected before the body is read still records the attempted method. `tools_count` comes from the `list_tools` handler and is correlated by `request_id`; it distinguishes an empty tool list from a non-empty list the client did not import.

The Gateway logs `gateway.token_rejected` with fixed, non-secret facts only: exception class name, capped segment count, fixed header categories (`jwt`/`at+jwt`/`other`, allowed algorithm or `other`), claim presence, and issuer/audience/client/subject allowlist booleans. It never logs the token, subject, client ID, header/claim values, or library exception text. Diagnostics are best-effort and never change the authorization decision. `gateway.device_denied` records the server-side reason (`scope`, `owner`, `revoked`, `unknown`, `account_required`, `device_scope`).

`get_account` reports the authenticated gateway account (issuer, verified subject, scopes, client ID) and connection mode. It never returns the bearer token. On a direct stdio adapter it returns `{"mode": "direct"}`; on a Gateway without account mode it reports the OIDC identity.

## RDR first, RDC fallback

Use RDR for remote shell, process, terminal and file work when the device is listed and ready. Use RDC only when RDR has no device or tool for the work, or when RDR reports that it did not execute the operation.

Before retrying or switching providers after a timeout, disconnect or ambiguous reply, query the execution record observed from RDR:

- `get_process` / `get_terminal` with the same `execution_id`/`terminal_id` and `epoch`.
- `read_process_output` / `read_terminal_output` from the returned cursor; the device runtime retains the record.
- `get_file_info` and the file revision for a write or edit.

If RDR returns `not_found` or `stale` for an id that was never executed, a read-only retry or an RDC fallback is safe. If the record exists, or the reply is ambiguous, do not replay a command, write, edit or input on RDC; continue with RDR using the same id and epoch. A lost start reply is ambiguous by design and must be resolved by lookup before any retry.

## Remote gateway (optional)

For devices behind NAT, or when a cloud agent should not reach device ports directly, run the self-hosted gateway. Direct connections keep working unchanged.

```text
MCP client ──HTTPS + OIDC bearer──▶ rdr-gateway ◀──outbound TLS── rdr-relay ──loopback──▶ rdr-server
```

- `rdr-relay` (core, stdlib) runs on the device. It dials the gateway's TLS agent listener, reports presence and readiness with heartbeats, and opens one TLS data channel per gateway request. It authenticates to the local runtime itself, so the gateway never holds a runtime token. Each data channel carries the ordinary RDR protocol.
- `rdr-gateway` (extra `[mcp]`) serves the same MCP tools as `rdr-mcp` over streamable HTTP. It keeps presence, readiness and usage counters only. Processes, terminals, epochs and files stay on the device, so a gateway restart loses no work: agents reconnect and callers resume by `execution_id`.

```bash
# gateway host
rdr-gateway device --registry /etc/rdr/gateway-devices.json add lab-1 --alias build-box   # prints the token once
rdr-gateway serve --registry /etc/rdr/gateway-devices.json \
  --agent-listen 0.0.0.0:7443 --tls-cert gw.pem --tls-key gw.key \
  --http-listen 0.0.0.0:443 --http-tls-cert mcp.pem --http-tls-key mcp.key \
  --public-url https://rdr.example.com/mcp \
  --oidc-issuer https://idp.example.com/realms/ops --audience rdr-gateway

# device
RDR_DEVICE_TOKEN=... rdr-relay --gateway rdr.example.com:7443 --device lab-1 --runtime 127.0.0.1:19090
```

For account login and automatic device pairing, see [Account Gateway 与设备配对](DEPLOYMENT.md#17-account-gateway-与设备配对).

Trust boundary and defaults:

- The agent listener is TLS only. The TLS handshake and the device hello each have a 10 s limit, and at most 64 connections may wait for their hello at once; further connections are closed on accept. A device proves itself with its registry token; the registry stores only the SHA-256 digest. `rdr-gateway device revoke ID` takes effect within one registry poll (default 1 s): the gateway closes the device's control and data connections and refuses reconnects, and the agent exits with code 3. Runtime token revocation on the device still works as before.
- MCP HTTP binds `127.0.0.1:8765` by default. A non-loopback bind refuses to start without `--http-tls-cert`. `--no-auth` is accepted only on loopback.
- Account Gateway accepts RFC 9068 JWT access tokens and Keycloak access tokens. Legacy Gateway accepts scoped JWTs from OIDC providers. The gateway reads the issuer's discovery document and JWKS and checks the signature, `iss`, `aud`, `exp` and `sub`. It publishes RFC 9728 protected-resource metadata so MCP clients can find the provider. Legacy Gateway uses `rdr:device:<id>` or `rdr:device:*` for unbound devices. Account Gateway requires `rdr:connect` and checks the device's owner. Devices outside the token's scopes are hidden from `list_devices`, `get_config` and recent calls, and calls to them fail with `[denied]`. Access ends when the JWT expires; keep provider token lifetimes short. The gateway does not do token introspection.
- `list_devices` separates presence (`online`: the relay is connected) from readiness (`ready`: the relay's last heartbeat could authenticate to the local runtime). It also reports `alias`, `revoked`, `epoch`, `identity`, `last_seen_seconds`, `relay_sessions` and open `channels`. A device that misses three heartbeats goes offline. The gateway announces its `--heartbeat` in `relay.welcome`, and an agent configured slower beats at the gateway's interval.
- Retries are safe only by id. After `[offline]` during `start_process`, call `start_process` again with the same `execution_id`. The runtime returns the existing record instead of running the command twice. Recovery after a disconnect is not exactly-once for commands started without an id.
- Lifecycle events (`gateway.device_online/offline/ready/not_ready/revoked`, `gateway.agent_denied`, `gateway.token_rejected`, `relay.connected/disconnected/channel_*`) are JSON lines on stderr. They never contain tokens or file contents.

## Diagnostic examples

```bash
rdr exec HOST:19090 "rg 'ERROR|timeout' /path/server.log | tail -200"
rdr exec HOST:19090 "pidstat -tid -p PID 1 5"
rdr exec HOST:19090 "perf stat -p PID -- sleep 10"
rdr exec HOST:19090 "perf record -F 99 -g -p PID -o /tmp/perf.data -- sleep 20"
rdr get HOST:19090:/tmp/perf.data ./perf.data
rdr connect HOST:19090 --terminal-id core-debug
```

Inside a stateful terminal, normal terminal workflows such as `gdb`, `top`, `python3`, `/proc` inspection, and cgroup investigation remain unchanged.

For a complex core dump, for example:

```text
rdr connect --terminal-id core-debug
  -> gdb binary core
  -> info threads
  -> thread 17
  -> frame 8
  -> info locals

transport disconnect

rdr connect --attach core-debug
  -> same GDB process and state
```

A second client may attach to `core-debug` at the same time under the default limit, for example to let a human observe or intervene while an Agent drives GDB.

## Deployment requirement

RDR must see the runtime it is expected to diagnose. Depending on the workload, this can require visibility into:

- target PID/thread namespace
- `/proc`
- cgroups
- logs
- binaries, symbols, and core dumps
- `perf` / ptrace permissions
- target-local metrics endpoints

RDR should also remain in a failure domain that survives the failures it is expected to diagnose. If the main service OOMs and kills RDR with it, fix the deployment boundary rather than adding another RDR API.

## Platform support

The supported release targets are Linux and macOS. Windows is outside the product and release-test scope.

The unchanged 0.8.0 implementation passed the installed-wheel platform matrix on Linux and macOS with Python 3.10 and 3.12 ([CI run 48378195996](https://github.com/feng-y/skill/actions/runs/48378195996)). The [platform workflow](../.github/workflows/rdr-platforms.yml) validates each release candidate from its own installed wheel. See [Agent-native validation](validation/agent-native-results.md) for capability and benchmark evidence and [0.7.1 platform results](validation/rdc-parity-results.md) for the previous NAT and Keycloak fixtures. A public deployment and a production IdP are environment-specific and are not certified by loopback CI.

## Known limits

Current baseline does not provide:

- terminal/session persistence across an RDR server process restart
- per-terminal or per-process ACLs
- durable output spool beyond the bounded in-memory history
- process/result recovery across an RDR server restart
- fleet management beyond the gateway registry (no UI, no database)
- parallel multi-connection file download
- resumable upload

These should be added only when real diagnostic workloads justify the extra protocol or lifecycle complexity.
