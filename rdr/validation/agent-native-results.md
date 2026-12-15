# RDR Agent-native validation

The implementation uses baseline `42692e5` (RDR 0.7.1). Local commits `e05275b` and `a8268af` contain native filesystem operations and detached PTY and system process support. The release commit contains the 0.8.0 version, mixed-version measurements, and the fresh-wheel tests. The controller owns [the plan](agent-native-plan.md).

## 0.8.0 pre-merge revalidation

The pre-merge candidate keeps version `0.8.0`. Its supported platforms are Linux and macOS. The [fresh-wheel CI matrix](../../.github/workflows/rdr-platforms.yml) runs the POSIX suite on each platform with Python 3.10 and 3.12. The Windows job and the Windows-only contract check were removed from default CI and build verification. The optional compatibility code remains in the package.

The replacement wheel is `rdr/dist/rdr_runtime-0.8.0-py3-none-any.whl`. Its SHA-256 is `807ae3776aba2611bbc892324b2a51b3f30be1219732a83b0a0db168a3ee47fc`. The sdist SHA-256 is `ad62058440634cc7759b275f551544a5898e1702767de6d9227d601703561157`. The build used `uv build rdr`. The test environments installed that wheel with `[mcp,system]`, cleared `PYTHONPATH`, and set `RDR_EXPECT_INSTALLED=1`. The wheel and sdist are archived in `.scratch/rdr-agent-native/premerge-final-dist/`.

| Environment | Result | Raw record under `.scratch/rdr-agent-native/` |
|---|---|---|
| Linux x86_64, Python 3.10.12, with the opt-in hc fixture | 136 passed, 4 skipped | `premerge-final-linux310.log` |
| Linux x86_64, Python 3.12.11 | 135 passed, 5 skipped | `premerge-final-linux312.log` |
| Linux x86_64, Python 3.10.12, `build.sh` rebuild from the sdist | Core 123 passed, 17 skipped. MCP 135 passed, 5 skipped. Managed start and stop passed with and without a token. | `premerge-final-build310.log` |
| macOS | Pending a macOS runner on this candidate | [Fresh-wheel CI matrix](../../.github/workflows/rdr-platforms.yml) |

- The pre-fix Linux Runtime returned `size=0, bytes=128, truncated=true, next_cursor=null` for `/proc/cpuinfo`. The wheel now returns cursors 128 and 256 on successive calls. The trace between the first and last read shows zero exec attempts. The suite reassembles `/proc/version`, `/proc/sys/kernel/pid_max`, and the sysfs CPU list byte for byte and checks exact EOF and out-of-range cursors. The sysctl only allows sequential reads from byte zero. The sysfs entry reported 4,096 bytes and contained five. Records: `premerge-before.log`, `premerge-sysctl-red.log`, `premerge-final-proc.log`, and `premerge-final-proc-exec.strace`.
- A Runtime stat of an unwritten FIFO timed out at two seconds before the fix. The wheel returns `type=fifo` and metadata. A regular file that uid 65534 could stat but could not read returns metadata and `lines_complete=false`. The suite checks a size-zero `/proc/kallsyms` larger than 1 MiB and ordinary files at the exact inspection limit. Records: `premerge-before.log`, `premerge-final-fifo.log`, and `premerge-final-permission.log`.
- MCP search coverage checks explicit `[limit]` for an oversized JSONL record, pending partial records, eviction and malformed records, and cancellation. The worker reports a skipped file when it encounters a line over 1 MiB. The directory probe hit the byte limit below 1,000 entries and returned 1,103 unique paths in two pages. Record: `premerge-final-directory.log`.
- Both installed-wheel suites reran the direct and relay MCP workflows. Python 3.10 also reran the hc fixture. The mixed-version check used the 0.7.1 and replacement 0.8.0 wheels in both adapter and Runtime combinations. It verified single and batch reads and paged search results. Records: `premerge-final-scenarios310.jsonl`, `premerge-final-scenarios312.jsonl` and `premerge-final-compat.json`.

The earlier Codex run and performance results below apply to the original wheel. The pre-merge run did not repeat those measurements. Keycloak and actual NAT remain unverified. The Python 3.10 suite emitted an asyncio subprocess teardown warning that also occurred on the 0.7.1 baseline.

## Original 0.8.0 artifact

| Environment | Result | Evidence in this worktree |
|---|---|---|
| Linux x86_64, Python 3.10.12, 0.7.1 source baseline | 120 passed, 3 skipped | `.scratch/rdr-agent-native/baseline-full.log` |
| Linux x86_64, Python 3.10.12, final 0.8.0 wheel with `[mcp,system]` and the opt-in hc fixture | 132 passed, 4 skipped | `.scratch/rdr-agent-native/final-linux310.log` |
| Linux x86_64, Python 3.12.11, final 0.8.0 wheel with `[mcp,system]` | 131 passed, 5 skipped | `.scratch/rdr-agent-native/final-linux312.log` |
| Linux x86_64, Python 3.10.12, earlier 0.8.0 build | `build.sh` passed the core and MCP wheel suites and the managed server start and stop checks | `.scratch/rdr-agent-native/C-build310.log` |

The original wheel and sdist are archived in `.scratch/rdr-agent-native/final-dist/`. The wheel SHA-256 is `5075768a681d7b2e556d3c48a71a036e5898c765a2ae4363c21baff4a539a7a3`. The sdist SHA-256 is `68de9992cb1821c23bf520162ff5cc905249ce234cdf85295fa652362218494f`. The build used `uv build rdr`. Every packaged Python module matched the source byte for byte. The test processes set `RDR_EXPECT_INSTALLED=1` and cleared `PYTHONPATH`. The MCP tests checked the adapter's installed package path. The CLI fixture ran the installed `rdr` entry point in a fresh process for each call.

The final suites covered file offsets beyond 1 MiB, tail reads, UTF-8 cursor boundaries, Unicode and space-containing paths, binary detection, batch errors, directory pagination, edit conflicts, rejected upload checksums, FIFO refusal, and I/O admission and disconnect cancellation. They also covered PTY identity checks, system process identity checks against an actual child, legacy frames, lost start ACK and exact-once retained execution, token revocation and scope isolation.

The original Linux suite included the ConPTY contract stand-in. The real Keycloak suite remained skipped, and the test relay ran on loopback with TLS and the fixture OIDC issuer. The run did not exercise an actual NAT or a production OIDC provider.

## Agent workflows

The [shared MCP scenario](../tests/agent_scenario.py) ran against direct stdio and the relay gateway on both wheel environments. Each run found a search match, read two files in one tool call and edited one occurrence. It started a process waiting for stdin and a detached PTY. A fresh MCP session rediscovered both, ran the test and recovered its exit code 0, then entered text into the PTY and read its exit code 7. The relay scenario waited for the old link to go offline before restarting it. The test verified the on-disk diff and zero streaming attachments.

| Wheel environment | Direct | Relay after reconnect |
|---|---|---|
| Linux Python 3.10 | 17 tool calls, 11,361 reply-text bytes | 16 tool calls, 10,928 reply-text bytes |
| Linux Python 3.12 | 17 tool calls, 11,354 reply-text bytes | 19 tool calls, 12,004 reply-text bytes |

All four workflows passed. The raw records in `.scratch/rdr-agent-native/final-scenarios310.jsonl` and `.scratch/rdr-agent-native/final-scenarios312.jsonl` include the diff, exits and per-call measurements. Gateway readiness polls occur outside the common scenario and are excluded from the table.

The opt-in hc scenario used real `hc run`, `hc get`, `hc send`, `hc wait` and `hc read` via the MCP process tools. It verified the response to input and exit code 0. It cleaned up its temporary program by its unique terminal name. The run used 18 MCP calls. It left existing hc terminals alone.

Codex CLI 0.173.0 also completed the edit and test against the direct MCP adapter on the final wheel. It made 10 MCP calls. One read returned `[not_found]` because the isolated fixture had no `CONTEXT.md`. The other nine calls completed. The independent fixture runner verified the exact file and test exit code 0. A repeat on the earlier 0.8.0 wheel made nine calls and reached the same outcome. The first attempt, before the fixture-specific tool allowlist and approval setting, stopped at the caller's approval requirement. The exit code of that Codex invocation was 0 even though the fixture failed. The evidence uses the edit, process result and independent test to decide success. The verdicts and raw tool events are in `.scratch/rdr-agent-native/codex-*-verdict.json` and `.scratch/rdr-agent-native/codex-*.jsonl`. These are capability runs on one fixture.

## Performance and compatibility

The [benchmark](e2e/agent_native_bench.py) interleaved warm MCP sessions on the same Linux host and directory. It verified all 500 lines of the single read, all 5,000 lines from ten files, and the exact 20 matches from 2,000 files. The RDC build used `d8a8b1198ce7de0928b6865e92a7c0ea37ba4f6b` with context lines set to zero and telemetry disabled. The benchmark warmed each tool twice. The MCP request includes the complete reply. Timing starts when the client calls the tool. The first-result metric measures the first complete MCP reply that contains the requested data. It does not measure the first TCP byte.

| Fixture | 0.7.1 p50 / p95 | 0.8.0 p50 / p95 | RDC p50 / p95 |
|---|---:|---:|---:|
| 500-line read | 1,111.8 / 1,530.2 ms | 10.7 / 23.2 ms | 9.8 / 22.6 ms |
| 2,000 files, 20 matches | 1,284.3 / 2,135.3 ms | 187.9 / 255.0 ms | 29.0 / 217.1 ms |
| Ten 500-line files | 11,696.4 / 15,620.3 ms | 21.6 / 32.5 ms | 42.8 / 94.9 ms |

The final series contains eight measured rounds per tool and zero failed comparisons. With eight rounds, the nearest-rank p95 is the maximum. The 500-line read ranged from 757.2 to 1,530.2 ms on 0.7.1, from 7.8 to 23.2 ms on 0.8.0 and from 7.1 to 22.6 ms on RDC. The local 0.8.0 result was about 104 times faster than the 0.7.1 median. The RDR and RDC single-file ranges overlap. The 0.8.0 search delivered the first result in 51.7 ms at p50 and finished in 15 to 20 tool calls. RDC finished in 2 to 12 calls. The two file read workloads each took one MCP call per round.

The sample captured Runtime and MCP adapter RSS high-water marks of 22,048 and 53,872 KiB for 0.7.1 and 23,500 and 54,992 KiB for 0.8.0. The RDC adapter reached 174,984 KiB. These values came from the benchmark processes and exclude short-lived children.

The warm Runtime trace counted zero exec attempts during the final 500-line read. On the same host, 0.7.1 ran `/bin/bash -lc`, its login profile, and the Python file helper during every read. The login profile executes additional programs on this host and contributes to the measured gap. The baseline multi-file tool ran the helper ten times. The new tool used one device request. Search still walks the tree in Python and streams records through the process output cursor. RDC uses ripgrep and typically completes the search with fewer tool calls. Read and search results carry more metadata in RDR. The benchmark reports complete response sizes and process RSS for the two RDR processes separately.

The mixed-version runs used the real installed adapters and Runtimes in both directions. They checked the same file and search outputs. The suite also retained the raw old-client exec and PTY frame tests. New SDK and CLI filesystem commands report `unsupported` when the server lacks `fs.v1`. The MCP file tools retain the original POSIX helper fallback.

The raw final samples, first-result latencies, response sizes and two mixed-version results are in `.scratch/rdr-agent-native/final-bench.json`. The earlier 20-round search and read series is in `.scratch/rdr-agent-native/bench.json`. Warm Runtime process traces are in `.scratch/rdr-agent-native/base-env-warm-read.strace` and `.scratch/rdr-agent-native/final310-env-warm-read.strace`. Use `--trace` for a separate process trace. Tracing adds overhead and its samples are outside the benchmark.

```bash
python rdr/validation/e2e/agent_native_bench.py \
  --baseline /path/to/0.7.1-venv/bin/python \
  --candidate /path/to/0.8.0-venv/bin/python \
  --rdc /path/to/DesktopCommanderMCP/dist/index.js
```

## Review notes

- macOS needs fresh-wheel runs before reporting platform verification for 0.8.0.
- A native filesystem call that is inside a slow kernel syscall can occupy one of the four admitted I/O slots until the syscall returns. Cancellation stops further work at the next check. The Runtime sends no automatic replay for a write, append or PTY input.
- OS process termination uses an observed PID, creation time and Runtime epoch. Linux uses a PID file descriptor where supported. On platforms without a PID file descriptor, psutil checks PID identity before signaling. A check-to-signal race remains. [psutil Process documentation](https://psutil.readthedocs.io/stable/#psutil.Process)
- Runtime process start deduplicates an id while its record is retained. On restart or retention expiry, inspect the outcome before deciding to run a side effect again.
- MCP uses cursor reads for detached PTYs. SDK streaming clients and POSIX `rdr connect --attach` still use attach and detach.
