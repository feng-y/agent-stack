# iscc real-environment verification — 2026-12-13

Host `c922a0f77865`, worktree `/code/b/skill-herdr-tools-iscc-20261213`, branch
`feat/herdr-tools-agent-facing-20261213`. Ran at commit `9e4dd58`. No merge, no
deploy, no observer Agent; disposable native probes only.

Versions: hc 0.1.23 · Python 3.10.12 · Node 22.23.2 · Claude Code 2.1.341 ·
Pi 1.7.0 · codex-cli 0.177.3

## Focused tests

- `herdr-tools`: 10 passed (was 9; added the `hc ls` shape regression).
- Chief Time shared contract (runs the herdr-tools suite): 10 passed.
- Chief Time `test_web_api`: 28 passed.
- Web: `tsc` clean, `node --test` 25/25, `vite build` OK.
- RDR `tests/test_mcp.py`: 9 passed, 1 skipped (opt-in real-hc fixture).

## Real smoke

- Installed with `pip install ./herdr-tools` in an isolated venv and through the
  documented per-host install; `doctor` and `list --local` return protocol 1.
- `list --local`: 15 live Agents with correct `app`, `status`, `managed`, `title`.
- `inspect` resolved Claude (`claude_registry`), Codex (`open_file`) and Pi
  (`pi_live_ref`); returned events matched the native JSONL. The disposable Pi
  session produced user+assistant events and a cursor bound to inode/prefix.
- Cursor continuity: a second read with the returned cursor returns
  `events: []`, `reset: false`.
- Resolution refuses guesses: a fresh Claude with no native log and a Codex whose
  log was already closed both stay `unresolved` (no cwd/title guessing).
- Guarded send: `not_ready` on a `done` Agent; wrong binding → `changed`; on an
  idle disposable Claude, `send` returned a receipt and the sent text appeared in
  the native log on read-back. `native_delivery` stays `unconfirmed` by design.
- Hoopoe viewer over real HTTP: unauthenticated `GET /herdr/agents` → 401;
  authenticated list and per-agent inspect → 200; path traversal → 404; the
  global route created no Goal store. Headless Chrome rendered `?view=herdr` with
  the list, managed labels, statuses, event detail and pending terminal evidence,
  and no dispatch controls.
- RDR MCP over real stdio against the local RDR runtime (`127.0.0.1:19090`):
  tool discovery and readOnly annotations for `list_agents`/`inspect_agent`,
  real `list_agents` and `inspect_agent` read-back, device-scope rejection
  (`other/t1`), and wrong-binding send rejection.

## Gap found and fixed (9e4dd58)

hc 0.1.23 `hc ls --json` reports `status` as a bare string plus a separate
`agent` field, and omits `labels`/`title`/`foreground`. `list_agents` assumed
`status.app`, so it raised `AttributeError` on the real host and could never
report managed membership. Fixed by normalizing both `hc get` and `hc ls` status
shapes and reading the full record per live Agent; added a regression test.
`list` now works and reports managed/title correctly.

## Remaining blockers / not exercised

- `hc machine ls` is empty: the remote `machine/t…` exec path and remote
  helper-failure semantics could not be exercised here.
- No paired remote RDR device; the RDR adapter was verified against the local RDR
  runtime only.
- Real Pi branch fork/switch (`session_before_switch`) and real log
  truncation/oversize-records are covered by unit contracts, not a live fixture.
- The disposable Claude was unauthenticated ("Not logged in"), so the successful
  send proves native message delivery and read-back, not a model reply.
- Unchanged intentional limits: guarded send is idle-only (hc done-state not
  elevated), native delivery is unconfirmed until read back, and no approval
  automation.
