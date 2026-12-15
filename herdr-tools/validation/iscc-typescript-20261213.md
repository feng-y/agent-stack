# iscc TypeScript real-environment verification — 2026-12-13

Host: the iscc HC host (`hc` 0.1.23, Python 3.10.12, Node 22.23.2). Worktree
`/code/b/skill-herdr-tools-iscc-20261213`, branch
`feat/herdr-tools-agent-facing-20261213`. Source commit for the release:
`0e3acdc` (includes the `isResolved` fix below). No merge, no deployment, no
observer Agent.

Runtimes present: Claude Code 2.1.341, codex-cli 0.177.3, Pi 1.7.0.

## Build and joint artifact

- `bash herdr-tools/build-release.sh` passes its 12 contract tests and packs
  `@feng-y/herdr-tools` 0.1.0 (`sha256 a8053e15…0000b`).
- `bash scripts/build-agent-release.sh <out>` assembles one committed release
  from `0e3acdc`: the shared tarball, `@feng-y/hoopoe-core` 0.1.0, the RDR wheel
  and the transitional Hoopoe host wheel. The joint verifier checks every
  artifact digest and that the shared-package provenance matches the manifest.
- `scripts/install-agent-release-node.sh` installs the exact shared tarball and
  the TS Core into a new Node prefix; no recompilation, no global install.

## Shared CLI and library

- The packaged CLI (from the joint prefix) returns protocol 1 for `doctor`,
  `list --local` (15 Agents, `partial: false`) and `inspect`.
- `inspect` resolves all three runtimes: Claude (`claude_registry`), Codex
  (`open_file`) and Pi (`pi_live_ref`); returned events match the native JSONL.
- Cursor continuation returns `events: []`, `reset: false`. A stale binding is
  rejected with `changed`; a non-idle Agent with `not_ready`.
- A closed Codex log and a fresh Claude with no log stay `unresolved`; no
  cwd/title guess.
- Negative paths: non-Agent terminal → `not_agent`, bad address → `invalid`,
  unknown remote machine → `unavailable` (send → `unconfirmed`), bad cursor →
  `invalid`.

## Guarded send and read-back

- On a disposable idle Pi session, `send` with the inspected binding returned an
  HC receipt and the message appeared in the native session on read-back.
  `native_delivery` stays `unconfirmed` and `atomic_session_check` false.
- Wrong binding → `changed` before any HC call.

## Hoopoe TypeScript Core (direct import)

The migration ref now exists: `skills/chief-time/core`, package
`@feng-y/hoopoe-core` 0.1.0, declaring `@feng-y/herdr-tools` 0.1.0 as its
dependency. It is a migration slice, not the running Hoopoe host.

From the joint-installed prefix, importing both packages directly:

- `HoopoeHerdr.handle` returns 200 for the global list and per-Agent detail,
  401 unauthenticated, 404 for non-GET/query/traversal, and `undefined` outside
  the Herdr prefix.
- Per-Agent detail hides `native.binding`, `identity` and `cursor`; only
  `agent`, `native{state,session,source}`, `events`, `observation`, `pending`
  and the page flags are present.
- `observeBound` with a real identity binding returns `observed` with
  `verification: not_a_verdict`; a reused cursor returns `observed` with
  `reset: false`; a mutated pid returns `identity_changed`; an unresolved
  native session returns `unresolved`.

A TypeScript consumer installed from the tarball compiled against the packaged
declarations and narrowed a resolved snapshot to its cursor.

## RDR MCP

The adapter was run over real stdio against a real RDR runtime, with the joint
CLI selected through `RDR_HERDR_TOOLS` (the production Python helper was not
replaced):

- Tool discovery includes `list_agents`, `inspect_agent` (read-only) and
  `send_agent_message` (not read-only).
- `list_agents` and `inspect_agent` returned live data for Pi and Codex.
- A non-local terminal is rejected by device scope; a wrong binding send is
  rejected with `changed`.

## Hoopoe global Viewer (legacy host, TS CLI)

The Python host remains the running Viewer during the migration and invokes the
shared CLI through `CHIEF_HERDR_TOOLS`. Over real HTTP: unauthenticated 401,
authenticated list/inspect 200, traversal 404, and no Goal store created.
Headless Chrome rendered `?view=herdr` with the Agent list, managed labels,
statuses, event detail and pending evidence, and no dispatch controls.

## Pi branch switch

A real Pi process loaded a session with two sibling branches. Inspecting the
live reference's `sib-b` leaf showed that branch; switching the live
reference to the sibling leaf returned `reset: true` with the sibling branch's
events. This exercises the resolver, transcript branch walk and cursor reset
against a real Pi process and session file. It is a controlled live-reference
leaf switch, not a TUI `/tree` interaction.

## Defect fixed

`Snapshot`'s discriminant is nested under `native`, so a TypeScript consumer
could not narrow to the page that carries the cursor and `snapshot.cursor` did
not type-check. Exported `isResolved` and the `ResolvedSnapshot` type; a
consumer from the packaged tarball now compiles and reaches the cursor.

## CI

On branch head `38f7cf4` all three pull-request workflows completed successfully:

- Herdr Tools (joint package build and installed CLI/library check): success.
- Chief Time verification: success.
- rdr platform matrix: success.

## Remaining blockers and explicit gaps

- `hc machine ls` is empty: the cross-machine `machine/t…` exec path and remote
  helper-failure semantics were not exercised on a second host.
- Without a second HC host, real remote inspection/send remain unverified.
- A real Pi TUI `/tree` branch switch was not driven; the controlled
  live-reference switch above is the available evidence.
- Exact native pending request/approval adapters and done-state guarded send
  remain unimplemented; `native_delivery` is unconfirmed until read-back.
- The TS Core is a migration slice; the running Hoopoe host is still the
  Python compatibility path.
- Production installs were not replaced; verification used isolated prefixes
  and `RDR_HERDR_TOOLS` / `CHIEF_HERDR_TOOLS`.
