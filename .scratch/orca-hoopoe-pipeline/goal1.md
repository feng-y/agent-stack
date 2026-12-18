# Goal 1: an Orca Bot runs a Todo as a Worker through Hoopoe dispatch

Branch `feat/bot-native-worker` (base main@47cfa9b, not pushed). Commits:

- `aeb2b29` Let a Bot run as a writable Worker in a checked Git worktree
- `46d892e` Dispatch a Todo to a Bot Worker without an hc terminal
- `b1811ee` Run a Bot Worker on the Bot's own Runtime and show its native session
- the commit that adds this file and `bot/acceptance/hoopoe-worker.sh`

Parked, not on this branch: `wip/bot-worker-hc-host` (hc as an optional host of the same drain). It has unit tests only and was never run for real.

Changed files: `bot/src/{host,cli,codex,claude}.ts`, `bot/test/worker.test.mjs`, `hoopoe/src/chief_time/{bot_worker,bot_cli,cli,lifecycle,native_reader}.py`, `hoopoe/tests/test_bot_worker.py`, `bot/acceptance/hoopoe-worker.sh`.

Naming: in Orca, "Runtime" is the server process and the CLI kind is `agent`. In this repo, Runtime means the CLI kind (claude / codex / pi). The Bot record keeps Orca's field name `agent`.

## Command

```sh
bot/acceptance/hoopoe-worker.sh /tmp/orca-bot-from-mac /tmp/goal1-uIw7F6/evidence
```

The script uses an isolated state: `XDG_STATE_HOME` and `CHIEF_HOME` live under `mktemp -d /tmp/goal1-run-XXXXXX`. It does not use hc and does not touch the user's chief-time profile. Hoopoe runs as `python3 -m chief_time.cli` from this checkout, and the Bot CLI is `node bot/dist/cli.js`. The full log is `goal1-evidence/run.log`. Each step has its own file in `goal1-evidence/<step>.out` and `.err`. The run went from 2026-12-18T12:12:07Z to 12:21:06Z.

## Bot source

The Bot is `/tmp/orca-bot-from-mac/`, the Orca Home mirror "Hoopoe dev worker". Its id is `63caa1ec-7e29-4f85-b3ac-8d3c7909f355`, its agent is `claude`, and it has no launch. The script only read it.

The sha256 before and after the run are identical (`goal1-evidence/bot-source-{before,after}.sha256`, step `bot-source-unchanged` exit=0). They also match the hashes the coordinator recorded on arrival:

```
46dc3c2e…24cf6f bot.json      1462986742…b5a7 SOUL.md      639bed2970…0f91882c MEMORY.md
ad453cbbd2…cc785ccbe memory/setup.md      d16262e312…fd9624 memory/imported-hoopoe-hoopoe-development.md
```

A script check found that no line of SOUL.md or MEMORY.md appears in any evidence file.

## Results

| # | What ran | Label |
|---|---|---|
| 1 | Claude Code Worker, Bot as imported (Todo `fix-page`, attempt 1) | 真实通过 |
| 2 | Codex Worker after `bot set --agent codex` (same Todo, attempt 2) | 未通过 (container blocker) |
| 3 | Claude Code after `bot set --agent claude` and then `bot set --model claude-sonnet-5-5 --effort high` (attempt 3) | 真实通过 |
| 4 | Host killed mid-turn, unknown state, no resend, resume of the same native session (Todo `crash-page`) | 真实通过 |
| 5 | Same dispatch twice gives one receipt | 真实通过 |
| 6 | `bot set --effort enormous` refused at admission | 真实通过 |
| 7 | Mid-turn observation from the native session record | 真实通过 |
| 8 | Unit tests: bot 25/25; Hoopoe 353 tests, 351 pass, 2 errors that already fail on main (missing commit fb6baf39 in this clone) | 隔离验证 |
| 9 | hc as an optional host (`wip/bot-worker-hc-host`) | 隔离验证 (unit test only, parked) |

### 1. Claude Code, attempt 1 (真实通过)

- Before the run: `a1-claude-before.out` shows `# pass 1 # fail 2`.
- Dispatch: `hoopoe dispatch fix-page --bot 63caa1ec-… --worktree …/worktrees/a1-claude` (step `a1-claude-dispatch`).
- Ledger row (`ledger-fix-page.out`): action `6a643f07fcc1d605e64d072566c37680e56490c5`, kind `launch`, state `confirmed`, association `bot:hoopoe-6a643f07…`. The Bot version is `648fa7bd…`, the event is `todo:6a643f07…`, and the receipt is `{eventId, state: pending, duplicate: false}`.
- Native session: `be27e944-fa26-4dc5-953c-aed8ed855296`. The native record shows the model `claude-opus-5-5`. The Bot status shows model null, because the Bot has no launch and the native CLI default applied.
- Tool calls as recorded in the native session (`attempt-1-native-calls.out`):
  - `Bash` read: `git status`, `cat src/page.js test/page.test.js`
  - `Edit` `src/page.js`, returned
  - `Bash` `node --test test/page.test.js`, returned
  - `Bash` `git add src/page.js && git commit …`, returned
- Candidate commit: `24d5e23743aea3617451a9b8be842b0f1e2d0dd8` "Fix pageItems so page 1 starts at the first item". `git diff --stat` shows `src/page.js | 2 +-`. `git status --porcelain` is empty.
- After the run: the script checked out the commit in a separate worktree. `a1-claude-after.out` shows `# pass 3 # fail 0`.

### 2. Codex, attempt 2 (未通过)

- Switch: `hoopoe bot set 63caa1ec-… --agent codex` printed `{"agent":"codex","launch":null}` with the new version `437ade0c…`. bot.json was not edited.
- Ledger row: action `09c421af3b23fcd45c743d09d873d424df6fa6fd`, attempt 2, state `confirmed`, Runtime `codex`, native session `01a28915-e304-7f00-bbc8-eb6b95bbf615`.
- The native rollout records `sandbox_policy.type = workspace-write`, `approval_policy = never`, model `codex/gpt-6.2-sol` and effort `high`. The model and effort come from the Codex config on this machine.
- Every command Codex ran returned this (`attempt-2-native-calls.out`):

  ```
  exec_command {cmd:"git status --short --branch && git rev-parse …"} -> exit_code 1, "bwrap: pivot_root: Operation not permitted"
  exec_command {cmd:"node --test test/page.test.js"}                -> exit_code 1, "bwrap: pivot_root: Operation not permitted"
  ```

- Codex made no edit and no commit. HEAD stayed at the base `0615c563…`, and `a2-codex-after.out` shows `# pass 1 # fail 2`. Codex's own reply says that it is blocked.
- A standalone probe gives the same failure: `codex exec --skip-git-repo-check -s workspace-write -C DIR …` printed `bwrap: pivot_root: Operation not permitted` (`goal1-evidence/probe-codex-probe.out`). Nobody switched to danger-full-access.

### 3. Claude Code after a model and effort change, attempt 3 (真实通过)

- Steps `set-claude` and `set-model` produced version `6f85c02b…` with launch `{model: claude-sonnet-5-5, options: {effort: high}}`.
- A switch back to claude with no launch gives version `648fa7bd…`, which equals the original version. This is expected, because the Bot definition is the same.
- Native CLI argv during the turn (`a3-model-running-argv.out`, only the launch flags): `claude --model=claude-sonnet-5-5 --effort=high --permission-mode=acceptEdits --session-id=7f3337e9-…`.
- The native record shows the model `claude-sonnet-5-5`. Claude Code does not record effort in its session record, so the evidence for effort is the argv above.
- Tool calls: `Bash` read, `Edit src/page.js`, `Bash node --test …`, `Bash git commit …`. All of them returned.
- Candidate commit: `dba6feee0ff6fcca2e6660af111a155ffc561158`, `src/page.js | 2 +-`. After the run: `# pass 3 # fail 0`.
- The `attempts.out` step lists all three attempts under one Todo `fix-page`. Each has its own Bot version, Worker, native session and Runtime (claude / codex / claude). The query also works per Worker and per session (`attempt-N-by-worker.out`, `attempt-N-by-session.out`).

### 4. Kill mid-turn and resume (真实通过)

1. The script ran `setsid python3 -m chief_time.cli dispatch crash-page …` in the background.
2. While a `Bash` step was running, the script took a status (`crash-running.out`): run `claimed`, scene step `{tool: Bash, state: running}`, native session `a22ecabf-1841-4f49-b237-579404f78758`.
3. At 12:18:49Z the script ran `kill -KILL -- -<pgid>`.
4. `crash-after-kill.out` shows ledger `confirmed`, run `claimed`, and pending `{"blocked":"native_outcome_unknown","next":"dispatch-resume hoopoe-38d8bc44…"}`.
5. `crash-redispatch.out` returned the same action, and the ledger still holds one event. Nothing was re-sent.
6. The script waited 130 s for the SuperAgent Run lease to expire. Then it ran `hoopoe dispatch-resume hoopoe-38d8bc44…`.
7. The ledger events became `["todo:38d8bc44…", "resume:3716647501f4…"]`, and the status shows run `done` with the same native session `a22ecabf…`.

The native record of that session shows the turn that was killed and the resumed turn in one file:

- 12:18:46Z `Bash` read
- 12:18:48Z `Bash` `sed … && node --test … && git commit`, whose result was written at 12:18:49.137Z, at the moment of the kill
- 12:21:00Z the resume prompt
- 12:21:02Z `Bash` verification
- 12:21:05Z `StructuredOutput`

Candidate commit: `c206055e3e17f323a98837870bac873417893bfa`. Before the run: `# fail 2`. After: `# pass 3 # fail 0`.

Limit: the kill landed after the commit command had already finished. The resumed turn therefore verified the work instead of redoing it. This run does not show recovery from a kill before any edit.

### 5. Dispatch dedupe (真实通过)

The script ran the same `dispatch fix-page … a1-claude` a second time. `a1-claude-dispatch-again.out` shows `"duplicate": true` with the same action `6a643f07…`. The native session record holds one prompt.

### 6. Effort refused at admission (真实通过)

`hoopoe bot set … --effort enormous` exited 1 with `bot_launch_option_unsupported:effort`. The Bot version did not change.

### 7. Mid-turn observation (真实通过)

The observation command was `hoopoe dispatch-status --session 7f3337e9-9804-41a8-998a-0973e6b3e696`. The script ran it while attempt 3 was running (`a3-model-running.out`). The output showed:

- attempt 3, Runtime claude, model `claude-sonnet-5-5`, effort `high`, run `claimed`, changes `M src/page.js`
- scene `{source: ~/.claude/projects/…/7f3337e9….jsonl, model: claude-sonnet-5-5, step: {tool: Bash, state: running}, lastActivity: 1797596314.159, gap: null}`

The scene is the native session record read by a durable byte cursor through `native_reader.read_exact`. There is no terminal screen. A missing record shows `gap: "native session record not found"`, and a replaced record shows `gap: "…replaced or truncated…"`. Both cases are covered only by unit tests.

Limit: during a live turn, pending also shows `native_outcome_unknown`. The cause is that BotHost cannot tell a running turn from a host that died. The scene step and lastActivity are the only liveness signal.

## Blockers

1. Codex Worker writes are impossible in this container. Codex's workspace-write sandbox needs bubblewrap, and `bwrap: pivot_root` is not permitted here. The user has to choose one of these options:
   - (a) Run Codex Workers on a host or container where bwrap works.
   - (b) Explicitly allow danger-full-access inside an outer sandbox that the user accepts.
   - (c) Use Claude Code only for now.
2. Claude Code Worker `Bash` has no OS sandbox. `--restricted` confines the file tools only.
3. A model that the provider rejects is not refused at `bot set`. In an earlier run, `--model ct-bitto/deepseek-v4.1-flash` reached the turn and failed with `API Error: 400 unknown provider`. Hoopoe then showed `native_outcome_unknown`. That run is not in the evidence directory. Effort is checked at `set`, but model is checked only by the provider.

## Smallest next step

Decide the Codex option from blocker 1. Then rerun `bot/acceptance/hoopoe-worker.sh /tmp/orca-bot-from-mac` on that host.

## Not done

- Chief-automated dispatch: only the explicit-user `dispatch` path exists.
- Skills, toolkits and MCP for Worker turns: they are refused with `bot_worker_tools_unsupported`.
- hoopoe-core (TS) and the web DTO: they still observe only Herdr terminals. The headless observation is in `dispatch-status`.
