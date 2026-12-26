# SuperAgent management integration

This record covers the stage chain that makes real Hoopoe management run on `@superagent/core`. Each stage first gives its design and self-review, then its actual result. Baseline is `f9ef9cf` on `feat/superagent-hoopoe-p1-20261213`.

See the [cross-stack capability map](../../docs/capabilities.md) for the ownership of workspace readiness, review, and completion.

## Hoopoe components

Hoopoe's native interaction work is four internal components. They are boundaries inside one Hoopoe, not services, Agents, schedulers or databases. Each runs as one `@superagent/core` Effect kind registered in `superagent-host/chief.ts`, and its transaction runs in the Python Store and bridge, which stay the single execution boundary. All four share the Effect states, the `actions` journal (one unresolved action per Todo, `begin_action` as the linearization point), Todo authority, the task context in `brief`, and herdr-tools. An unknown receipt is never sent again, and only `status` or a person settles it. Progress analysis, supervision and acceptance stay in the Chief Run.

| Component | Input | Output | Authority | Stops at |
| --- | --- | --- | --- | --- |
| Authorization | a person's confirmed decision (`ct grant-permission`, `ct revoke-permission`, `ct grant-environment`, `ct revoke-environment`), the Todo's authority, the live card | for a native approval or answer, a `native.decision` inbox event; for environment repair, a grant row naming one exact request, and `environment_scope` at `begin_action` | the only source of a person's decision; the Chief cannot write it | a card that changed, a revoke, another Todo's Worker, a used grant |
| Approve | SuperAgent approval wait with a `hoopoe.native` delivery (migration step 1) | `nativeDecisionExecutor` over Hoopoe's native port (`native_decide`, `native_outcome`), no journal row | one `allow_once` or `deny` the person gave for one live request, after `claimDecision` and the bridge's live-card recheck | absent only on a pre-key refusal; every other unproven outcome is unknown |
| Environment Repair | Effect `hoopoe.environment {todo, revision}` | `doctor` before and after, journal state | the operation, version and fingerprint of one environment grant | preflight refusal is absent; drift or a different artifact stays unknown |
| Answer | SuperAgent input wait with `questions` and a `hoopoe.native` delivery (migration step 2) | `nativeDecisionExecutor` calling the port's `answer` (`native_decide` with answers), no journal row | the person's exact answers to one live native question, validated by core against the questions, after `claimDecision` and the bridge's live-card recheck | confirmed only on `answerMatch: true`; absent only on a pre-key refusal; every other outcome is unknown |

- Authorization reads only what a person confirmed. A Chief text, a model's decision or a Worker's request is never a grant. Workspace trust, login and global permission prompts are never decided by any component. With PR #241 merged, a card whose `blocker.kind` is `authentication`, `workspace_trust`, `runtime_error` or `unknown` is not an approval and goes to the person.
- Approve trusts only the receipt fields herdr-tools states. `atomic_session_check` is false, so Approve never claims the card recheck and the keys were one atomic step.
- Answer delivers only answers a person queued with `ct grant-permission --decision answer --answers JSON` for one live question card. It reuses the wait, the Effect and the executor of Approve. A Chief, a model or a Worker never supplies the answers. With no grant the Chief uses `ask`. Answer never approves, and Approve never answers.
- No TypeScript types are added for the components. `chief.ts` already holds their typed Effect inputs and the executor table. A parallel TypeScript implementation of the Store transactions would make two implementations.

## S1. Management entry and single owner

### Current state (evidence)

- `chief-time start` (`deployment.start`) binds a native Chief terminal, sets `chief.mode`, and calls `start_driver`. `start_driver` runs `chief-time driver` in a background hc terminal.
- `cli.driver` holds `<root>/driver.lock` and loops `reconcile_once`. That is `identity.reconcile`, `group_chat.sync`, `collect_verdicts`, the `group_chat.deliver_*` sends, then `tick`.
- `tick` runs `retirement.advance` and `observe_workers`, then sends one wake to the native Chief. `observe_workers` turns hc facts into `inbox` rows through `Store.observe`, `worker.inspect`, `fire_timers` and `ensure_followups`.
- `Store.prepare_wake` selects the unsettled inbox rows of ready Todos and stamps them with one `wake_id`.
- Every Chief write command (`claim`, `settle`, `send`, `launch`, `ask`, `update` with a generation, and others) passes `cli.actor`. `actor` requires `HC_TERMINAL_ID` to be the bound native Chief.
- User intake (`add`, `bind`, `answer`, `stop`) passes `group_chat.human_only`.

### Goal

A Profile can run its management on SuperAgent. The user enters through the same `start`, `start-driver`, `driver` and `stop` commands. Exactly one owner advances the Profile at a time. Todo, Worker, authorization and history stay in the existing Store.

### Data and state authority

- The Store stays the authority for Todos, Workers, authority grants, inbox, decisions and history.
- `<root>/engine.json` holds `{"engine": "superagent"}`. It is Profile configuration, like `thread.json`. A missing file means the native engine.
- `<root>/superagent/superagent.db` is the SuperAgent store. It owns sessions, runs, timers, memory and effects for this Profile.
- A Todo maps to the scope `{module: "hoopoe", owner: <profile id>, workRef: <todo id>}`. Inbox rows without a Todo use `workRef: "profile"`.

### Call and transaction boundaries

- `chief-time start --engine superagent` is user-only. It holds `lifecycle.lock`. A rerun while the host holds `driver.lock` returns `already_running`; a native driver holding it is refused. The command writes `engine.json` first, which fences native Chief commands, then calls `Store.engage_superagent`. That transaction refuses an auto native Chief, an open wake, or a `prepared`/`unknown` action when switching from native, then sets `chief.mode='auto'`. On an owning SuperAgent Profile, resume skips that action check, because every in-flight action belongs to an Effect. On refusal the command writes back the previous owner, so a refused switch leaves the native path working. Then it calls `start_driver`.
- A crash between the file write and the Store commit leaves `engine.json` at superagent with no SuperAgent store. The Core starts no Driver for it: `chief.health` is not `superagent` yet. A rerun treats that as a native owner: it either completes the switch or writes `native` back on refusal. A rerun on a Profile whose SuperAgent store exists keeps superagent on refusal.
- `engine.json` that is unreadable or names an unknown engine raises `Conflict` in every reader. It never falls back to native.
- `cli.driver` with the superagent engine keeps `driver.lock` and runs the host `superagent-host/host.ts` as a child. The lock fd passes to the child, so the lock stays held while the host lives, even if the Python parent dies. The parent restarts a crashed host with backoff while the Profile is not stopped.
- The host calls `superagent_bridge.py` op `poll`. One Python process runs `identity.reconcile`, `group_chat.sync` and `observe_workers`. It returns the Profile mode and the pending inbox rows. Pending uses the same selection as `prepare_wake`, extracted to `Store.pending_events`.
- The host submits each row as event `hoopoe:inbox:<id>` to its scope, then calls op `ack`. `ack` sets `settled=1, disposition='superagent'` only on rows that are still unsettled and unwoken. A crash between submit and ack resubmits the same event id, and `EventLog` dedupes it.

### Fences against a second dispatcher

- `cli.actor` refuses when the engine is superagent. No native Chief command can claim, settle, send or launch.
- `cli.tick` refuses when the engine is superagent. The old wake path and the `deliver_*` sends run only inside `reconcile_once`, which the native driver alone calls.
- `deployment.start` without `--engine superagent` refuses on a superagent Profile.
- `driver.lock` makes the native driver and the host mutually exclusive.

### Changed files

`cli.py`, `deployment.py`, `store.py`, `superagent_bridge.py`, new `skills/chief-time/superagent-host/{package.json,host.ts}`, bridge tests, this record.

### Failure and recovery

- Host crash: the parent restarts it. SuperAgent recovers runs, timers and effects from its SQLite file. Unacked inbox rows resubmit with the same id.
- Parent crash: the host keeps the inherited lock and stays the single owner. A new `driver` refuses until the host exits.
- `stop`: `chief.mode='stopped'`. The host sees it in the next `poll` and exits. The parent then exits.

### Required checks

Bridge unit tests for `pending_events`/`ack`/fences. A real isolated Profile: `add` and `bind` a disposable hc worker, `start --engine superagent`, observe the inbox row arrive as a SuperAgent event and get acked, a second `driver` refuses, a native `tick` and `actor` refuse, SIGKILL of the host restarts it without duplicate events, `stop` ends both processes.

### Done when

The checks above pass on a real isolated Profile, with the existing Todo and Worker identities unchanged.

### Self-review

- Reuse instead of new mechanism. `driver.lock`, `start_driver`, `observe_workers`, the `prepare_wake` selection and `actor` stay the single implementations. No second poller, no second inbox, no new fact table.
- `retirement.advance` and the `deliver_*` sends are not run by the host. They are side effects and become Effects in S3.
- `engine.json` is outside the Store. A schema bump would force every Profile to migrate for an opt-in mode. The file is written under `lifecycle.lock` before the Store row, so a crash leaves a stopped Profile that a rerun converges.
- No persistent state machine in Effect or Run changes in S1, so no TLA+ change.

### Result

- Commit: see the S1 commit on this branch.
- Real acceptance `docs/superagent-evidence/s1-acceptance.sh` on an isolated Profile passed 16 of 16. Log: `docs/superagent-evidence/s1-20261213.log`. It covers the real `add` and `bind` events arriving as SuperAgent events and handed off in the inbox, a second driver refused, native `tick`, `claim` and `start` refused, an idempotent rerun, a SIGKILLed host restarted with the next real `worker.done` ingested once, an orphaned host keeping `driver.lock`, `stop` ending the host, and unchanged Worker identity and Todo authority.
- Unit tests in `tests/test_superagent_bridge.py` pass 10 of 10. The switch-boundary cases fail when the owner write-back is removed. Affected suites `test_driver`, `test_deployment`, `test_state`, `test_mailbox`, `test_handoff`, `test_product` and `test_delivery` pass 110 of 110.
- `start_driver` launches `chief-time driver` through `hc run`, which does not carry this checkout's `PYTHONPATH`. The acceptance runs the same `driver` entry in a test hc terminal that carries it. An installed `chief_time` does not need this.
- The host is ingress-only at the end of S1. Its runtime is not wired, and it does not start Runs. S2 wires the Chief runtime.
- Not covered by a real fault: a crash between `submit` and `ack`. The resubmitted id is deduped by `EventLog`, which P0 already covers.

## S2. Chief runtime and supervision decisions

### Current state (evidence)

- The native Chief is a Codex, Claude Code or Pi terminal. A wake tells it to load `SKILL.md`, run `brief` and `inspect`, read Worker replies with `group-message`, act through CLI commands, and `settle`.
- `views.inspect_todo` returns the Todo, eligibility, Workers, action history, timers, memory, worktrees and reviews. `group_native` holds the captured native Worker replies that `group_chat.sync` writes.
- `Store.change_todo` with a generation applies the automatic Chief rules. It refuses user-authority changes and cancel, and completion needs explicit evidence, no open decision, no unmet dependency and no unknown native action. `Store.ask` dedupes by `ask_key`.
- `Store.check_generation` requires a non-null native Chief binding. S1 leaves an earlier native binding in place, so `identity.reconcile` and `group_chat` still treat that terminal as the Profile's controller member.
- Codex 0.177 on this host. The read-only sandbox cannot run shell commands (bwrap `pivot_root` fails). With user config it exposes `tmux_type` and the clawsec connector through MCP and plugins. With `--disable shell_tool,unified_exec,code_mode_host,plugins,remote_plugin,apps,browser_use,hooks,multi_agent,image_generation,goals`, `-c mcp_servers={}` and `--sandbox read-only`, its router refuses `exec` ("code-mode host is disabled") and `apply_patch` (read-only sandbox), and no file is created. `--ignore-user-config` drops the local gateway provider that the supported login uses, so requests time out. User config therefore stays, minus MCP, plugins and the listed features.
- Claude Code 2.1 with `--tools ""` and `--strict-mcp-config` lists no callable tool except structured output in its init event.

### Goal

Every SuperAgent Run of a Todo scope asks a real native Chief what to do next from the Todo's facts. The Chief returns decisions only. Each side effect runs as an authorized Effect, and its receipt comes back to the same session as the next Run. A Chief follow-up timer wakes the session without a user message.

### Data and state authority

- Todo, Worker, decision and authority facts stay in the Store. The Chief never writes them directly.
- SuperAgent owns sessions, runs, timers and effects in `<root>/superagent/superagent.db`.
- `<root>/superagent/chief/chief-sessions.json` maps a SuperAgent session id to the native session. For Codex that is the thread id from `thread.started`. For Claude Code it is the UUID passed to `--session-id`.
- Switching to SuperAgent now archives a native Chief binding into `binding_history`, clears it and bumps the generation, the same way `activate` replaces a Chief. `check_generation` accepts a null binding only when `engine.json` says superagent. `engine()` moves to `store.py` so the Store and `deployment` share one parser.

### Run flow and boundaries

1. `definition.batch` folds all events claimed for one scope into one Run. A deferred answer still runs alone.
2. The runtime calls bridge op `brief`. It returns `inspect_todo`, the last native Worker replies from `group_native`, and read-only workspace evidence per bound Worker cwd (`git status --short`, `git log --oneline -5`, `git diff --stat`, a truncated `git diff`). The runtime adds this scope's effects from `agent.effects.list`.
3. The prompt carries `SKILL.md` as the Soul, `superagent-host/chief.md` as the SuperAgent operating contract, the Run's events and the brief. The adapter runs the native Chief with no side-effect tool and a JSON schema. Codex resumes its thread with `codex exec resume`. Claude Code resumes with `--resume`.
4. The decision is `{summary, actions[]}`. Each action maps to one Effect or one follow-up.
   - `send {target, text}` becomes `hoopoe.send`, which is not idempotent. Authorize rechecks that the Todo is ready, grants `send`, and binds the target. Execute uses `HC.send` with the target-ready check and the `[superagent-op:<id>]` marker. In S2 its `status` answers `unknown` only. S3 adds the receipt rule.
   - `update {status, nextAction, evidence}` becomes `hoopoe.update`, which is idempotent. Execute calls `change_todo` with the generation and the revision from the brief. A revision conflict whose values are already applied confirms. Any other conflict fails without retry. Before `completed`, authorize denies while this scope has a pending, claimed or unknown effect.
   - `ask {question, basis, options}` becomes `hoopoe.ask`, which is idempotent. It calls `Store.ask` with `ask_key` set to the operation id.
   - `check {argv}` becomes `hoopoe.check`, which is idempotent. It runs only argv whose prefix is on an allowlist (`git diff|log|status|show`, `python3 -m pytest|unittest`, `pytest`, `node --test`, `npm test`), without a shell, in the bound Worker cwd, with a timeout. The output tail is the receipt.
   - `followup {seconds, reason}` calls `input.followUp`, a durable SuperAgent timer.
5. Operation id is `hoopoe:<todo>:<eventDigest>:<index>:<kind>`, where `<eventDigest>` is the first 16 hex characters of sha256 over the Todo id and the first event id. A receipt event id embeds the operation id, so a raw event id would grow every turn past the 200-character limit. The follow-up timer id is `chief:<eventDigest>:<index>`, under the timer's 64-character limit. The timer `chief:fallback`, one per Todo, wakes the Chief an hour after a decision that left a native turn, a dispatch or an `open_mr` open without a `followup`; any other decision cancels it. Effects are recorded with the event ack, so a Run that crashes records none, and a replayed Run cannot collide with them.
6. The runtime drops a `send` to a target that still has a pending, claimed or unknown `hoopoe.send` in this scope, and says so in the Run summary. This is the logical no-blind-resend guard.
7. SuperAgent writes the receipt event `effect:<id>:<attempts>:<state>` to the source session. That event starts the next Run.

### Fences against bypass

- The native Chief process has no shell, no file write, no MCP and no plugin. It can only answer.
- The bridge executors are the only callers of `HC.send`, `change_todo` and `ask` for this Profile. Native Chief commands stay fenced by S1.

### Changed files

`store.py` (engine parser, engage archives the binding, `check_generation`), `deployment.py`, `superagent_bridge.py` (ops `brief`, `authorize`, `send`, `update`, `ask`, `check` on the managed Profile), new `superagent-host/{chief.ts,chief.md}`, `host.ts`, bridge tests, this record.

The P1 slice ops `setup`, `observe`, `todo` and `revoke` and `superagent/acceptance/hoopoe/slice.ts` are scripted test paths with their own root rule. They are retired here. Their evidence stays at `a5d74b1`. `worker.sh` stays because the S1 acceptance uses it.

### Failure and recovery

- Native Chief fails or times out: the Run fails retryable, and SuperAgent retries the events until a Run succeeds, after 5 seconds at first and at most 30 minutes apart.
- Host crash inside a Run: the claim expires, the Run replays, and no effect was recorded.
- Lost session map entry: the next Run starts a new native session. The brief still carries every fact.

### Required checks

Bridge unit tests for `update` idempotency, completion denial with an open effect, `check` allowlist, and the binding archive on switch. A real isolated Profile: one Todo with a disposable worker, the real Codex Chief decides a `send` from the Todo facts, the send's `confirmed` receipt event starts the next Run, and a Chief follow-up timer fires a Run with no user message.

### Done when

The real Chief loop above runs on the real entry, and every side effect in it is an Effect record with a receipt.

### Self-review

- No second context source. `inspect_todo`, `group_native`, `change_todo`, `ask` and `HC.send` are the existing implementations.
- Hoopoe's own `ensure_followups` fallback still produces inbox events through the S1 poll. Chief follow-ups use the SuperAgent timer, which is the component's documented wake path. Neither duplicates the other's facts.
- `check` runs code that the Worker wrote. That is the same trust as running the Worker's tests by hand, and the allowlist keeps the Chief from naming arbitrary programs.
- No new persistent state machine in Effect or Run. The switch archive reuses the `activate` transition. No TLA+ change.

### Result

- Core defect found by the first real run and fixed in `superagent/src/superagent.ts`. `submitReceipt` woke the RunScheduler inside the Effect settlement transaction. The tick inherited the store's transaction context, so every drain threw `superagent_transaction_context_required` and no receipt continued the session. `dispatchEffects` and `resolveEffect` now wake after their transactions commit. New test `F10` fails with the old wake (two drain failures, no second Run) and passes with the fix. Core suite 63 pass, 0 fail, 1 skipped (MySQL).
- Host defect found by the same run. The follow-up `scheduleId` embedded the event id and broke the 64-character timer limit (`invalid_timer`). Operation ids had the same growth. Both now use the `<eventDigest>` of step 5.
- Real acceptance `docs/superagent-evidence/s2-acceptance.sh` on an isolated Profile with the real Codex Chief, log `s2-20261213.log`. The Chief read the Todo facts and sent the Worker an instruction. Its `confirmed` receipt event started the next Run. The Worker's `worker.done` reached the Chief, which did not take it as acceptance and asked the Worker for evidence. Four Chief follow-up timers fired Runs with no inbound message. Two sends, two delivered markers, no unknown, no repeat, no failed Run, Todo left `blocked` for a person. 8/9 passed on the run. The ninth check counted lines of a one-line list. After the count was fixed, the same check re-read from the preserved run dir passes (2 confirmed, 2 delivered).
- Bridge tests 14/14. Chief Time regressions after the `store.py` change: driver 7, deployment 6, state 21, mailbox 8, handoff 15, product 14, delivery 39, all OK.
- Open for S3. `hoopoe.send` still calls `HC.send` directly with its own marker and has no `status`. A send and an `update` in one decision both passed in this run only because send ignores the Todo revision.

## S3. Reliable execution and HC receipts

### Current state (evidence)

- After S2, `hoopoe.send` calls `HC.send` directly with a `[superagent-op:<id>]` marker. It has no `status`. An HC error outside the known kinds makes the Effect unknown, and nothing can ever resolve it except `resolveEffect`, which no Hoopoe entry calls.
- The P1 bridge `status` op that inferred absent from 200 screen lines plus 90 s was in the slice ops that S2 deleted. No code path infers absent from a screen now. S3 must not bring one back.
- HC has no idempotency key and no fencing. `hc send` waits for a person's unfinished draft. herdr-tools states the same limits: an HC receipt does not prove native delivery, there is no atomic compare-and-send, an unconfirmed send is never retried blindly, and request-scoped approval has no evidence yet (`herdr-tools/README.md`).
- Hoopoe already has a durable receipt for sends, used by the native Chief and by `deliver_queued`.
  - `actions` rows move `prepared → unknown → confirmed | absent`, or `prepared → cancelled`.
  - `prepare_action` checks the generation, the Todo revision, readiness, authority, the bound Worker identity, one unresolved action per Todo, and that the same logical send is not already confirmed.
  - `begin_action` rechecks all of that and commits `unknown`. That commit is the in-flight boundary.
  - The message carries `[chief-msg:<action id>]`. HC `started: true` confirms. Anything else stays `unknown`.
  - `group_chat.sync` upgrades `unknown` to `confirmed` only when the Worker's own native transcript holds a reply correlated to the exact marked payload (`correlated_input`). It never infers absent.
  - A person runs `reconcile-action <id> confirmed|absent --evidence`. That command is not fenced by S1.
  - Completion is refused while the Todo has an unknown action.
- Retire is Store-owned. Completing a Todo with `retire` authority and an accepted Pi delivery prepares a `retire` action. `retirement.advance` confirms it from the terminal's exit readback. The native `tick` runs `advance`. The S1 `poll` does not.

### Goal

Every Hoopoe send from SuperAgent goes through the existing action journal, so one Effect has exactly one action row. The Effect's `status` reads that row. Unknown stays unknown until native transcript evidence or a person resolves it. Absent is reported only where the journal proves no call was made.

### Contract

- Operation identity. Action id = first 40 hex characters of sha256 over the Effect operation id. The Worker sees `[chief-msg:<action id>]`, so the existing native correlation works unchanged.
- Authorize. The Effect `authorize` stays advisory (readiness, `send`, bound target).
- Recheck and claim. `execute` runs `prepare_action` with the revision the Chief saw, then `begin_action`. A conflict in either is a non-retryable failure with no HC call. A `begin_action` conflict also cancels the prepared row. This covers revocation (authority removed, Worker unbound) and a person's edit after the decision (revision changed).
- Call. `HC.send(binding, marked(text), ready_only=True)`. `not_ready_before_call` records an absent attempt and defers the Effect without spending an attempt. An identity `Conflict` records absent and fails without retry. HC `started: true` records confirmed. Any other HC error or a missing `started` records unknown, and the bridge exits 3.
- A later write from the same decision waits for an earlier send to settle. An external revision change still invalidates the old decision.
- For confirmed CI failures, the host records one send per Todo, Dispatch and candidate. Core checks the current Goal, Worker, route, worktree, pipeline and failed jobs again before calling HC. An unconfirmed readback on the same candidate defers the send. A changed candidate invalidates it.
- Only a required job with status `failed` can trigger a local repair. The Task must grant `launch`, `send` and `worktree`, and the original HC Worker must still qualify for `send --repair-of`. Core checks those conditions again inside `begin_action`. A native Pipeline owns its own repairs.
- The same send Effect carries the repair. The Worker tests and reports a new local commit against that instruction. The original Dispatch retains its report. The message grants no push, merge or release. Analysis-only messages keep the original Dispatch even if the user grants development authority while a message waits.
- Status, by action row.

  | Row | Probe | Why it is trusted |
  | --- | --- | --- |
  | none | absent | HC is called only after `begin_action` commits the row |
  | prepared | cancel the row, then absent | a late `begin_action` from a stale executor now fails |
  | cancelled, absent | absent | recorded before any call |
  | unknown | unknown | only native correlation or a person may settle it |
  | confirmed | confirmed with the row's receipt | HC `started`, native reply, or person evidence |

  An absent probe lets SuperAgent run the send again under the same action id. `prepare_action` reopens an absent or cancelled row and refuses any other state.
- Host. A bridge exit other than 0 and 2 now throws, so a crashed bridge counts as unknown, never as a clean failure.
- Order. The Chief's `update` is recorded after the other intents of the same decision, so a send prepared at the revision the Chief saw runs first.
- Approve. HC has no request-scoped approval with evidence. The SuperAgent Chief has no approve action. A decision that needs approval goes to the person through `ask`.
- Retire. `poll` also runs `retirement.advance`, as the native `tick` did. `update` passes `delivery` (an accepted native reply id) to `change_todo`, so a completion under `retire` authority prepares the existing retire action. The retire receipt stays the terminal exit readback.
- Launch stays a person or harness step in this stage. S4 binds Workers through the real `bind`.

### Changed files

`superagent_bridge.py` (`send` through the journal, new `status`, `poll` runs `advance`, `update` passes `delivery`), `chief.ts` (status executor, crash is unknown, update last, `delivery` field), `chief.md`, `worker.sh` (also accepts the `chief-msg` marker), bridge tests, this record.

### Failure and recovery

- Host or bridge crash before `begin_action`: the claim expires, the Effect becomes unknown, `status` finds no row or a prepared row and returns absent, and the send runs again once.
- Crash after `begin_action`: the row is unknown. The Effect stays unknown. Other Todos continue in their own scopes. This Todo cannot send again or complete until the row settles.
- Native reply arrives: the next `poll` upgrades the row, the next reconcile returns confirmed, and the receipt event wakes the Chief.

### Required checks

Bridge tests on a real SQLite Store: each status row; a stale `begin_action` after the cancel fails; a crash after `begin_action` stays unknown and blocks a second send on that Todo but not on another Todo; revocation and a revision change make no HC call; a person's `reconcile-action` settles the probe. One real run on an isolated Profile: an injected unknown send is not resent, the other Todo keeps working, and a native reply or a person's reconcile continues the Chief.

### Done when

No Hoopoe send leaves SuperAgent outside the action journal. Every unknown send is resolved only by evidence.

### Self-review

- No second journal. The Effect is the intent and retry owner. The action row is the HC dispatch record and the only place native evidence lands. `status` is a read of the row, plus the prepared-row cancel that the native path also uses.
- No new persistent state or transition. `cancel_action` and the `prepare_action` reopen already exist. The stale-executor race is two SQLite transactions that both require `prepared`, so one of them wins. A counterexample test covers it, and no TLA+ change is needed.
- No claim that HC supports fencing or idempotency. The marker is a correlation id for evidence, not a dedupe key.

### Result

- `hoopoe.send` now runs `prepare_action`, `begin_action`, `HC.send` with `[chief-msg:<action id>]`, and `action_result`. The new bridge op `status` follows the table above. A bridge exit other than 0 and 2 is unknown on the host. The Chief's `update` runs after the decision's other intents. `poll` runs `retirement.advance`. `update` passes `delivery`.
- Bridge tests 18/18 on a real SQLite Store, covering the journal send, a busy target that is absent and reuses the action on retry, an unknown send that is never resent and holds only its Todo (and blocks its completion until a person reconciles it), a crash before the call that is absent and fences the stale executor, and revocation or a changed Todo making no call. A mutation without the prepared-row cancel fails the stale-executor test.
- Real acceptance `docs/superagent-evidence/s3-acceptance.sh`, log `s3-20261213.log`, real Codex Chief, two Todos with two Workers. An `hc` wrapper on the driver's PATH delivered the first send to Worker A and then returned non-JSON, a real lost receipt. The host was killed with SIGKILL after that. Run 2 passed 11/11:
  - A's send stayed unknown after the restart and a follow-up Run, and Worker A received it exactly once.
  - Todo B's send confirmed and its `worker.done` Run completed while A was unknown.
  - A could not complete.
  - A person's `reconcile-action` with the Worker log line confirmed the action. The Effect was settled by `status`, and its receipt Run completed.
  - No Todo completed without a person, and no Run failed.
- Run 1 failed two checks with one cause. The host set `runLeaseMs` to 15 minutes, so the killed host's Run leases blocked both scopes (`run_busy` 350 times) and nothing ran after the restart. The core heartbeat already renews a live Run every `claimLeaseMs / 3`. The override is removed, so a crash now holds a scope for at most the 120-second default lease.
- Observed. After the Chief opened an Ask, its `update` in the same decision was denied, because a Todo with an open decision is not ready. The Chief read the denial correctly.
- Not covered by a test here: the native transcript upgrade of an unknown send, which is the existing `group_chat.sync` path. The test Workers have no native transcript.

## S3b. Environment repair inside delegated authority

### Current state (evidence)

- `origin/fix/superagent-environment-20261214` (9782617) adds `superagent/environment`. `agent_environment.py install` places the versioned rm-root guard, its registration and the `superagent-environment` executable. It is idempotent, preserves unrelated settings, and refuses an unmanaged native hook unless the operator passes the reviewed `--adopt-sha256`. `doctor` is read-only and returns `{schema, version, runtime, ok, checks}`. Hoopoe's `doctor` reads it as `checks.runtime_environment`. The component states that it issues no authority and claims no request-scoped approval.
- Todo authority is a set of strings (`send`, `launch`, `worktree`, `merge`, `rook`, `accept`, `retire`). Only a person sets it. `change_todo` with a Chief generation refuses authority changes. No authority names a host, runtime or file.
- The `actions` journal has a free-text `kind`. `prepare_action` and `begin_action` check `kind in authority`, and `begin_action` commits the in-flight boundary.
- Request-scoped permission. herdr-tools reads pending screen and native question candidates as evidence only. It has no request id, no exact command and arguments bound to a live request, and no receipt for an approve or deny. `hc keys` and a generic terminal confirm are not request-scoped. No native capability exists here today.

### Goal

One real closed loop. A person grants a scoped environment repair. The Chief sees the failing health check, asks for the supported repair, and the Effect runs it through the action journal with a recheck, then rechecks health and resumes the Worker. The same request outside the grant does not run.

### Authority

- New Todo authority `environment`, set only by a person like the others. It says the Todo may request environment repairs. It is not implied by `send`.
- New grant, also set only by a person: `ct grant-environment --todo <id> --runtime claude-code --home <dir> --claude-dir <dir> --operation install`. One grant binds one Todo, the host it was granted on, one runtime, the canonical (`realpath`) target directories, one supported operation, the component version that `doctor` reports, and the artifact fingerprint (SHA-256 of the resolved `superagent-environment` CLI and its `rm-root-guard.py`). `ct revoke-environment <grant>` revokes it. The table `environment_grants(id, todo_id, host, runtime, home, claude_dir, operation, version, fingerprint, created, revoked)` holds the grants. The Chief has no path to write it, and a Todo cannot use another Todo's grant.
- Supported operation is `install` without `--adopt-sha256`. That covers a missing component and a managed hook whose version drifted. An unmanaged hook, a conflicting registration and `disableAllHooks` stay refused by the installer and go to the person.

### Run flow

1. Anomaly. `brief` adds `environment`, the Todo's own grants with each target's read-only `doctor` result.
2. Grant match. The Chief decides `repair {grant}`. It becomes `hoopoe.environment`, target the grant id. Authorize is advisory and denies a grant of another Todo.
3. Execute. The bridge takes the target lock (revision 2 below). A busy lock fails retryable before any row changes. It copies the component once into a private snapshot, reads `doctor` from that snapshot, and builds the evidence for this attempt from current facts: host, `realpath` of both directories, the `doctor` version, the snapshot fingerprint and the operation id.
4. Linearization point. On the first attempt `prepare_action` and then `begin_action` run. `begin_action` rechecks, in the transaction that commits `unknown`, the generation, the Todo revision, readiness and authority, the grant being active and owned by this Todo, the target fields, and the evidence against the grant. A requeued attempt finds the row `unknown` and runs `recheck_environment`, which checks the same scope plus the row's generation and revision. A retry cannot reuse an old action's evidence or a stored version string.
5. Install, then `doctor` again. `confirmed` needs exit 0 and an after `doctor` that is `ok` with evidence still matching the grant, which means the same version and fingerprint. `absent` needs the component's structured `"refused": "preflight"` on the first attempt. Everything else, including a timeout, a refusal on a retry, an unproven partial install, and non-JSON output, stays `unknown`. The receipt keeps both `doctor` results.
6. Recheck. `repair_status` confirms an `unknown` row only when the current `doctor` is `ok` and its evidence matches the grant. A healthy target from another artifact stays unknown. A `confirmed` row replays its receipt without a second install.
7. Resume. The receipt event wakes the Chief, which resumes the Worker with an ordinary `send`. The send waits while the repair is unknown, because `prepare_action` allows one unresolved action per Todo.
8. Close or wait. Completion follows the Todo's existing authority. The Store refuses it while an action is unknown or a decision is open. Otherwise the Chief asks a person.

Evidence is read just before the linearization point. If the artifact changes in that window, the install has already run under the new artifact. The confirm and status checks then see a different fingerprint and leave the row unknown. This is the same boundary as a revoke after `begin_action`.

### Changed files

Merge 9782617. `store.py` (grant table, grant and revoke, `environment` authority, `environment_scope` in `begin_action` and `recheck_environment`), `cli.py` (two person-only commands), `superagent_bridge.py` (`brief.environment`, `fingerprint`, `evidence`, `target_lock`, ops `repair` and `repair_status`), `chief.ts` and `chief.md` (`repair`), tests, models under `evals/chief-time/model/`, this record.

### Failure and recovery

- Crash during install: the row is unknown. The target lock stays held until the installer child exits too (revision 2). `repair_status` settles it only with matching healthy evidence. Otherwise the idempotent executor requeues, rechecks the current scope, and installs again under the lock.
- Grant revoked, version or fingerprint changed, target redirected by a link, host changed, Todo revised, or generation replaced before the recheck: no install runs. An unknown row stays unknown and blocks completion until evidence or a person settles it.
- Two executors on one target: the second fails retryable on the lock and changes nothing. An old executor that still holds the lock submits once, and only an unknown row accepts a result.

### Formal gate

`bash evals/chief-time/model/verify-environment.sh <logdir>` runs SANY on both modules, then TLC on the positive model and on each negative control. Each negative control removes one guard and must violate its named rule. Two models split the space, because one combined model multiplies about 17M states by about 20M.

- `ChiefEnvironment` checks the executor and journal. Bounds are two Todos, two grants (one per Todo, one target each), two concurrent executors, versions v1 and v2, generation 0..1, and revision 0..1. It includes crash at any step, revoke, upgrade, drift, a person's install, and lock-free status. Invariants are `InstallScoped` (an install starts only when Todo ownership, the active grant, the version, the generation and the revision held at the recheck, evaluated on the real state), `OneInstaller`, `NoFalseAbsent`, `NoFalseReceipt` (confirmed only with granted-version health), and the action property `ConfirmedStays`. Negative controls are `noLock`, `sharedGrant`, `staleRecheck`, `absentTimeout`, `statusAnyVersion` and `staleSubmit`.
- `ChiefRecovery` checks the whole flow per Todo: drift, grant match, repair, recheck, Worker resume by send, receipt, and completion or a person's decision. It covers two independent Todos, at most two repairs and two sends each, and person grant, revoke, answer and manual fix. It treats the repair executor as the outcomes `ChiefEnvironment` proves. Invariants are `RepairOnlyInGrant`, `OneUnresolved`, `NoBlindResend`, `AbsentMeansUnwritten`, `NoUnknownCompletion` and `Independent`. Negative controls are `noGrantCheck`, `parallelActions`, `resendUnknown`, `absentOnRetry` and `completeUnknown`.
- The first TLC run of `ChiefEnvironment` found a real counterexample. Attempt 1 crashed after writing, and the retry's preflight refusal recorded `absent`. The model and the bridge now allow `absent` only on the first attempt.
- A first gate run showed one negative control was vacuous. `absentAfterWrite` removed only a guard on the ghost variable `wrote`, which code cannot observe, and the first-attempt guard still held. `RepairAbsent` now uses only the implementable first-attempt guard, and the replacement control `absentOnRetry` removes it.

| Model step | Code |
| --- | --- |
| `Lock`, release on crash | `superagent_bridge.target_lock`, inherited by each component child (revision 2) |
| `Begin` (atomic) | `prepare_action` then `begin_action`, which calls `environment_scope` in the transaction that commits `unknown` |
| `Recheck` | `Store.recheck_environment` |
| `Refuse` / `Start` / `Finish` | `environment("install", ...)` with a 120 s timeout |
| `Result` (only from unknown) | `repair` then `Store.action_result` |
| `Status` | `repair_status` with `environment_evidence_matches` |
| `Free`, `OneUnresolved` | `prepare_action` "another action on this todo remains unresolved" |
| `Complete` | `change_todo` completion guards |
| `SendSettled` | S3 send journal, `status`, `group_chat.sync`, `reconcile-action` |

What the models do not prove: the installer's own convergence and its preflight write-freedom (taken from its code), and liveness of the model's decisions.

### Required checks

Bridge tests on a real Store and the merged component with temporary targets: each review boundary above makes no install; a granted repair confirms with before and after evidence; only a first-attempt preflight refusal is absent; a timeout stays unknown; status ignores health from another artifact; a retry rechecks the current revision; the lock holds a second executor; a composition test runs anomaly, repair, recheck and resume with one unresolved action per Todo. Mutations of the lock, the retry-absent rule, the generation and revision recheck, status evidence, and the Todo ownership check must each fail a test. The formal gate passes. One rerun of the revised real acceptance, including host stop and terminal cleanup.

### Self-review

- No second installer, guard or doctor. The bridge calls the component's CLI.
- `CREATE TABLE IF NOT EXISTS` without a schema version bump. The table is new on this unreleased branch.
- Revision 2 replaced the reason-string mapping with the component's structured refusal field.

### Result

- Formal gate 15/15, raw logs in `docs/superagent-evidence/s3b-formal/`, TLC from tla2tools 1.7.4. SANY parses both modules. `ChiefEnvironment` is exhaustive with no error: 17,004,208 distinct states, 183,865,577 generated, depth 25. `ChiefRecovery` is exhaustive with no error: 20,088,324 distinct states, 127,399,393 generated, depth 35. All 11 negative controls violate their named rule.
- Bridge tests 28/28, and the chief-time suite 291 tests OK (18 skipped) on the final code. Mutations of the lock, the retry-absent rule, the generation and revision recheck, status evidence, and Todo ownership each fail a test.
- Real acceptance attempt 2, log `s3b-run2-20261213.log`, real Codex Chief, same script with per-Todo grants, passed 9/9. The Chief repaired the granted target through a confirmed Effect, with receipt `before.ok` 0, `after.ok` 1 and version 0.1.0. It resumed the Worker with a `send` after the receipt, and the Worker reported all steps done. It then opened an Ask for the person, as the Todo's acceptance requires, and did not complete the Todo. The revoked target stayed unrepaired. No Run failed. The host and driver exited after `ct stop`, and `hc ls --all` shows no leftover terminal.
- Attempt 1 (commit bef30ae) is not a pass. Review found its recheck too narrow, its `absent` rule too broad, and a grant shared across Todos. The design above replaces it. Its run is kept below as history.
- Real acceptance attempt 1, log `s3b-20261213.log`, real Codex Chief, two isolated targets with a drifted managed hook, one granted and one revoked. It passed 7 of 9 checks:
  - The Chief chose `repair` for the granted target, the Effect confirmed, and `doctor` turned `ok`. The receipt holds `before.ok` 0 and `after.ok` 1.
  - The Chief then resumed the Worker with a `send` created after the repair confirmed.
  - The revoked target stayed unrepaired and no repair ran for it.
  - No Todo completed without a person and no Run failed. One Ask Effect failed with "Todo changed or not eligible for a new decision", because an earlier `update` had raised the revision. The next Run asked again at the new revision.
- The two failed checks were "stop ends the host" and "disposable terminals removed", with one root cause. `SuperAgent.stop()` waits for `runScheduler.stop()` and does not abort the native Chief child, so `ct stop` drains the in-flight Run with no deadline. That Run completed at 16:56:48.624, and `driver.log` records the stop at 16:56:48.626. The script checked at 16:56:44, after a fixed 12-second sleep. Its `hc rm` of the still-running driver terminal failed, and `hc ls` without `--all` hid the finished terminal afterwards. The script now waits up to 180 seconds for the host and driver to exit, kills and removes both terminals, and checks with `hc ls --all`. The leftover terminals of S2 (t284) and attempt 1 (t28m) were removed by exact address.

### Revision 2. Granted bytes, writer lifetime lock, structured refusal

Review of b1eb40b found four gaps, and a later probe found a fifth.
- The bridge fingerprinted the CLI that PATH named, then ran PATH again, so different bytes could run.
- The lock file lived in each Profile root, so two Profiles on one host could write one target at once.
- `absent` relied on matching 0.1.0 reason text.
- A version bump needed a stated rule.
- The probe SIGKILLed the bridge while its installer child ran. The child lived on, and a second executor took the lock, because `subprocess.run` closes descriptors in the child and the lock belonged to the parent alone.

Assumptions. One trusted local user owns the Profiles, the targets and the interpreter. The bridge does not defend against a malicious process of the same uid, which can replace the snapshot or the interpreter. Targets are on a local filesystem with working `flock`. A manual `superagent-environment install` run outside Hoopoe does not take the lock. The installer's compare-before-replace turns a concurrent change into a write-phase error, which stays unknown.

Design.
- Granted bytes. `environment_snapshot` reads the CLI and `rm-root-guard.py` once into a private temporary directory and fingerprints those bytes. Every `doctor` and `install` of one attempt runs `sys.executable -I <snapshot>/agent_environment.py`. `doctor` compares the installed assets with its own directory, which is the snapshot, so a confirmed receipt proves the target holds the granted bytes. `grant-environment`, `brief` and `repair_status` use the same snapshot path.
- One lock per target on the host. `target_lock` takes `flock` on the target directories themselves (`home` and `claude_dir`, sorted, deduplicated), opened read-only. Every Profile that names the target meets the same lock, and the lock writes nothing into the target.
- Writer lifetime. The bridge passes the locked descriptors to every component child with `pass_fds`. A `flock` belongs to the open file description, so the lock is held while any process that has it open is alive. A killed bridge leaves the lock with its live installer until that installer exits. The 120 s timeout kills the direct child and waits for it before the parent releases. The component starts no grandchild. Hoopoe sets no deadline for an orphaned installer and does not assume it exits.
- Status under the lock. `repair_status` takes the same lock. While a writer is alive it returns unknown and changes nothing. With the lock it cancels a prepared row, replays a terminal row, or settles an unknown row only from matching healthy evidence.
- Structured refusal. Component 0.1.1 splits `install` into `preflight`, which returns the planned writes, and the writes. Any error before the first write raises `Refused`, and the CLI output carries `"refused": "preflight"`. The bridge records `absent` only for that field on a first attempt. A refusal text without the field, from any version, stays unknown.
- Version change. A grant pins version and fingerprint. A new component gives a new snapshot fingerprint, so `environment_scope` refuses the old grant before any install. A person grants again after review.

Formal model `ChiefArtifact`. It has two Profiles on one target, artifacts A and B labelled v1 and C labelled v2, at most two replacements of the PATH artifact at any step, and a granted A at v1. Each Profile has a parent and at most one writer. The parent can crash at any step, the writer then keeps running until it exits, and a new parent can start at once. It covers snapshot, check, run, writer exit, timeout, finish, crash and lock-guarded status. Invariants are `RunsGrantedBytes`, `OneWriter` (at most one live installer, whoever its parent was), `WriterHoldsLock`, `StatusSeesQuietTarget` and the action property `AbsentIsRefusal`. Negative controls are `reresolve`, `labelOnly`, `profileLock`, `textRefusal`, `parentLock` (the lock dies with the parent) and `statusNoLock`.

| Model step | Code |
| --- | --- |
| `Lock`, `Held`, `Free` | `target_lock` on the target directories |
| `Snapshot`, `Check` | `environment_snapshot`, then `environment_scope` with the snapshot fingerprint |
| `Run`, `WriterExit` | `environment(script, "install", ..., lock=lock)` with `pass_fds` |
| `Timeout` | `subprocess.run(timeout=120)` kills and waits for the child |
| `Finish` | `repair`: `refused == "preflight"` on a first attempt is absent, else unknown or confirmed |
| `Crash` | bridge killed; the child keeps the inherited descriptors |
| `Status` | `repair_status` under `target_lock` |

The gate checks the TLC exit code as well as the named outcome. A positive case needs exit 0 and the complete-search line. An invariant violation needs exit 12 and a PROPERTY violation exit 13. CI runs `ChiefArtifact` in `chief-time-eval.yml` on every change. `ChiefEnvironment` and `ChiefRecovery` run in `chief-time-formal.yml` when a model changes, on dispatch and weekly. Both use the pinned tla2tools 1.7.4 with its SHA-256.

#### Revision 2 result

- Formal gate 20/20 under the exit-code gate, raw logs in `docs/superagent-evidence/s3b-formal/`. `ChiefArtifact` is exhaustive with no error: 26,470 distinct states, 88,883 generated, depth 39. All 6 of its negative controls violate their named rule. The unchanged `ChiefEnvironment` and `ChiefRecovery` reran once under the new gate with the same state counts as before (`big-models-gate.out`).
- Bridge tests 33/33, component tests 3/3, chief-time suite OK (18 skipped). Mutations each fail a test: re-resolving PATH for the install, a per-Profile lock, reason-text refusal, absent on retry, a lock not inherited by the child (the probe's counterexample), and status without the lock.
- `test_a_killed_parent_leaves_its_writer_holding_the_target_lock` runs the real bridge process and a real install from the snapshot with a 3 s pause after the last write. After SIGKILL of the bridge the installer is alive, a second `target_lock` gets nothing, status is unknown, and a second repair fails retryable. After the installer exits, status confirms from healthy granted evidence. Process exit is read with `kill(pid, 0)`, plus `/proc` state on Linux to see an unreaped zombie.
- Real acceptance on the frozen commit deda2aa, log `s3b-run4-20261214.log` (`candidate deda2aa… uncommitted 0`), real Codex Chief, passed 10/10, including the new check that the confirmed receipt's fingerprint equals the grant's.
- History, log `s3b-run3-20261214.log`, 9/10 and not counted. A comment cleanup rewrote the repo component under test during the run. The first repair confirmed at 14:36:04 with the granted fingerprint. The component changed at 14:36:38. The Chief then saw `doctor` fail against the new bytes and asked for another repair, which was refused before any install with "current environment evidence differs from the grant". The Chief then asked a person. The final health check failed because the target still held the granted bytes. This was an unplanned real replacement of the artifact, and the old grant did not widen.
- Limit. A killed bridge leaves its snapshot directory in the temp dir. The bytes are the public component.

## Evidence provenance

Runs before revision 2 executed on an uncommitted tree over a base commit and did not record a tree hash. Each row names that base and the commit that landed the tree. Equality of the run tree and the landed commit is not proven for those rows. Every acceptance script now prints `candidate <HEAD> uncommitted <n> diff-sha256 <hash>` as its first line.

| Log | Base | Landed in | Outcome |
| --- | --- | --- | --- |
| `s1-20261213.log` | f9ef9cf | 82fe04c | 16/16 |
| `s2-20261213.log` | 82fe04c | 372bc89 | 8/9 on the run. The ninth check miscounted a one-line list and passes when re-read from the preserved run dir. |
| `s3-20261213.log` | 372bc89 | 1f2ae75 | Run 1 (lower block) failed 2 checks and is history. Run 2 (upper block) passed 11/11. |
| `s3b-20261213.log` | b0a39bb | bef30ae | 7/9, history, superseded by the design in b1eb40b |
| `s3b-run2-20261213.log` | bef30ae | b1eb40b | 9/9, superseded by revision 2 |
| `s3b-run3-20261214.log` | 976e17d + uncommitted revision 2 | deda2aa | 9/10, contaminated by an edit of the component under test, history |
| `s3b-run4-20261214.log` | deda2aa, clean | evidence commit | 10/10 |
| `s3b-formal/` | revision 2 tree | deda2aa | 20/20 under the exit-code gate |
| `s3c-run1-20261214.log` | ac3e3a4, clean | evidence commit | 13/13, deny judged by text, see the review finding |
| `s3c-formal/` | ac3e3a4 tree | ac3e3a4 | 6/6 under the exit-code gate |
| `s3c-formal-rev2/` | 45d73eb tree | 45d73eb | 16/16 under the exit-code gate |
| `s4-run1-20261213.log` | 2915c14, clean | f3c5ec2 | 11/16, environment failure, history |
| `s3c-run2-20261213.log` | 4f093f7, clean at start, herdr-tools main 37f3e56, Answer edits made in the tree during the run | evidence commit | 11/13, two checks expected a confirmed Codex allow, history |
| `s4-run2-20261213.log` | 4f093f7, clean at start, Answer edits made in the tree during the run | evidence commit | 17/17, not a frozen-tree result |
| `answer-formal/` | 7e7f7f1 tree plus the uncommitted model split | evidence commit | 8/8 under the exit-code gate, shared definitions identical |

## S3c. Request-scoped native permission

Migration step 1 replaced the approval half of this stage. The design below, `permission_grants` for `allow_once` and `deny`, actions of kind `permission` for approvals, `permission_status` history settling and `s3c-acceptance.sh` describe the retired path and the evidence of runs 1 and 2. The current path is in [superagent-ownership-migration.md](superagent-ownership-migration.md#step-1-native-approve). Migration step 2 retired the answer half too, including the Answer section below, `ChiefPermission` and `ChiefAnswer` ([step 2](superagent-ownership-migration.md#step-2-native-answer)). `s3c-acceptance.sh` revision 3 drives the current path.

### Current state (evidence)

- `hc` 0.1.23 alone gives a blocked terminal only `Status.kind` and `msg`. Its inputs are `send`, `keys` and `interrupt`, and a key press cannot name the request it answers.
- The repo's herdr-tools now has the missing surface. `herdr-tools card <address>` returns one interaction card: `kind` (`approval` or `question`), `request_id`, `binding` (terminal, session and transcript identity), `tool`, the full `command`, `native_call_id`, `ready` and the screen it was read from. `herdr-tools approve <address> --binding --request --decision allow_once|deny` claims the request, rechecks the card, sends the keys of that one choice, and returns an `InteractionReceipt`.
- The receipt states its own limits. `native_delivery` is always `unconfirmed` and `atomic_session_check` is always `false`. The card recheck and the keys are two `hc` calls, so a request can change between them. `native_result` is read from the transcript after the keys. Every local refusal is thrown before any key. After the first key every outcome is returned as a receipt.
- The installed `~/.local/bin/herdr-tools` is an older Python build without `card` or `approve`. The acceptance builds the candidate from the repo and points `CHIEF_HERDR_TOOLS` at it.

### Authority

- New Todo authority `permission`, set only by a person.
- `ct grant-permission --todo <id> --worker <address> --decision allow_once|deny` reads the live card and stores one row in `permission_grants(id, todo_id, address, binding, request_id, native_call_id, tool, command, decision, created, revoked)`. It refuses a card that is not a ready approval, a tool outside `Bash` and `exec`, a card without a native call id, and a Worker not bound to the Todo. `ct revoke-permission <grant>` revokes it. The Chief has no path to write the table.
- A grant is the person's decision on one exact request. It is not a rule and it covers no later request.

### Run flow

1. `brief.permissions` lists the Todo's active grants that no unknown or confirmed action used.
2. The Chief decides `permission {todo, revision}`. It becomes `hoopoe.permission` with `idempotent: false`. Authorize is advisory and refuses a missing authority or a grant of another Todo.
3. The bridge reads the card. A read failure fails retryable before any row changes.
4. `prepare_action` and then `begin_action`. `permission_scope` runs in the transaction that commits `unknown`. It checks the grant is active and owned by the Todo, the action's decision equals the grant, no other action used the grant, the Worker is still bound, and the live card's binding, request id, call id, tool and command all equal the grant.
5. `herdr-tools approve` with the grant's binding, request id and decision. A structured local refusal is `absent`. A receipt with `submission: hc_returned` and the native result the grant implies is `confirmed`. Everything else, including a timeout, non-JSON output and a remote error, stays `unknown`.
6. `permission_status` settles an `unknown` row only from the transcript event of the bound native call id. A `confirmed` row replays its receipt. An `unknown` row is never sent again.

### Formal gate

`ChiefPermission` has two Todos, three executors and two requests per Worker. A request can be replaced at any step, a person can decide it in the terminal, a grant can be revoked, and an executor can crash after claim or after keys. Invariants are `KeyUnderGrant` (a key goes only to a live request under an active grant checked at begin), `OneKey`, `NoFalseConfirm` and `AbsentMeansNoKey`. Negative controls are `noBeginRecheck`, `staleGrant`, `resendUnknown`, `confirmOnChange` and `absentOnUnconfirmed`.

### Result

- Formal gate 6/6, raw logs in `docs/superagent-evidence/s3c-formal/`. SANY parses the module. The positive model is exhaustive with no error: 4,471,663 distinct states, 27,612,252 generated, depth 29. All 5 negative controls violate their named rule.
- Bridge tests 45/45 and the chief-time suite 311 OK (18 skipped). Mutations of the scope recheck, confirm-on-return, resend of unknown, single use, status ignoring the decision, status matching any call, absent on unconfirmed, absent on a remote error, a grant for any tool, and authorize without a grant each fail a test (10/10).
- Real acceptance on the frozen commit ac3e3a4, log `s3c-run1-20261214.log` (`candidate ac3e3a4… uncommitted 0`), real Codex Chief, three real Codex Workers blocked on a native `exec` approval, passed 13/13. The `allow_once` grant was confirmed and its command created the marker. The `deny` grant was recorded `declined` and its marker never appeared. The Todo without a grant got no decision, and the Chief asked the person. Claims stayed in the isolated herdr-tools state and the Codex config holds no trust for the disposable folders.

### Review finding after run 1

- herdr-tools `nativeOutcome` and the bridge's `permission_status` treat any `tool_result.is_error` and a loose text match as `declined`. A Bash command that ran and failed sets `is_error` too, so a `deny` grant could be confirmed by a command that ran.
- Real transcripts show Codex writes the same `aborted by user` output and `turn_aborted` event for a denial through the prompt and for an interruption. A Codex transcript cannot prove a denial. The `declined` in run 1 rests on that text.
- `HC.herdr_approve` treats every structured error code from a local refusal as `absent`. Only the codes that herdr-tools throws before the first key prove that no key went out.

Revision 2 below fixes all three on the Hoopoe side.

### Revision 2. Hoopoe settles only from the component's outcome

Ownership. herdr-tools (card, approve, transcript reading, receipts) belongs to the component line of PR #241. Hoopoe does not parse transcripts and does not fork herdr-tools. The defect, four real counterexamples and the interface Hoopoe needs went to the component owner. The receipt and history must carry one per-call outcome: `ran` (the call executed, any exit code), `rejected` (an explicit native denial), or no proof.

Hoopoe changes.
- `permission` confirms only when the receipt names the grant's `request_id`, has `action: approval` and `submission: hc_returned`, and its `native_outcome` maps to the grant's decision (`ran` to `allow_once`, `rejected` to `deny`). It no longer reads `native_result`.
- `permission_status` confirms an unknown row only from the `outcome` of the bound call's event. `is_error` and the text no longer count.
- `herdr_approve` records `absent` only for the codes herdr-tools throws before its first key: invalid, changed, not_agent, unresolved, ambiguous, unsupported, not_ready, limit. `unavailable` stays unknown, because the CLI reports any unexpected crash with that code.
- With the current component, which has no outcome field, every permission action stays unknown and is never sent again. The Chief then asks the person. Nothing passes on a missing interface.

Formal gate. `ChiefPermission` now has a grant decision (`allow` or `deny`) and a transcript observation per request: `ran`, `rejected`, or `aborted`, which a denial and an interrupted run both write. An allowed command may still be interrupted. `NoFalseConfirm` says a confirmed allow ran and a confirmed deny ended without running. New negative controls are `errorIsDecline` (a failed command counts as a denial) and `abortIsDecline` (an abort counts as a denial). Both violate `NoFalseConfirm`. The positive model is exhaustive with no error: 102,701,501 distinct states, 636,861,163 generated, depth 29. All 7 negative controls violate their named rule.

`ChiefPolicy` is the design gate for a person's standing rule that derives a one-request grant. It covers policy create and revoke, a change of the target identity, a person revoking a derived grant, cross-Todo scope, a matcher wider than the rule, and an unknown delivery. Invariants are `KeyUnderPolicy` (a key goes only to a request covered by an active rule on an unchanged target, never to a grant the person revoked) and `OneKey`. Negative controls are `crossScope`, `wideMatcher`, `noPolicyRecheck`, `rederive` and `absentOnUnknown`. The positive model is exhaustive with no error: 9,750 distinct states, depth 19. The standing rule itself is not implemented in this branch. A derived grant is delivered by Approve, so it would also stay unknown until the component outcome exists.

Checks. Bridge tests 45/45. Mutations each fail a test: the old any-code-is-absent rule, a receipt check without `request_id` and `action`, and status from `is_error`.

## S4. Two real development Todos under one Chief

### Goal

The formal `chief-time start --engine superagent` runs a real Chief over two isolated development Todos. Each Todo has a real Codex coding Worker in its own disposable git repository. The Chief dispatches, supervises, verifies with `check` and corrects within the Todo's authority. A fault on one Todo does not stop the other, and recovery repeats no confirmed action.

### Reuse

No new state. The run uses the S2 Chief Run, the S3 send journal (one unresolved action per Todo, unknown never resent, a person reconciles from evidence), the host restart of S3 and the `check` allowlist. `ChiefRecovery` already covers the per-Todo flow, so no new model is needed. Permission and environment repair are not used, because S4 needs no native approval. Workers run `codex -a never -s danger-full-access` with an in-memory trust override, so no prompt appears and the Codex config is not written. The `workspace-write` sandbox needs bwrap `pivot_root`, which this host refuses, so a sandboxed Worker cannot write a file. Each Worker's cwd is its own disposable repository, but nothing outside the Worker's instructions confines it there.

### Plan

1. Two fixtures. `a` is a Python package with an unimplemented `slugify` and one visible unittest. `b` is a Node module with an unimplemented `toRoman` and one visible `node --test` file. Each Todo goal states the full rules. Hidden tests exist only in the acceptance script.
2. Two idle Codex Workers, one per repository. Todos `s4-a` and `s4-b` get authority `send` only, so the Chief cannot complete them, launch or merge.
3. Fault. A wrapper around `hc` delivers the first send to Worker `a` and then reports a lost connection, so that Effect is unknown. The script then kills the host with SIGKILL, and the driver restarts it.
4. Todo `b` runs to verified code while `a` is unknown.
5. A person, played by the script, reconciles `a`'s unknown send with the exact transcript evidence of Worker `a`. The Chief continues `a`.
6. The script stops the host, runs the visible and hidden tests in copies of both repositories, and cleans up.

### Done when

- Both Chief dispatches reach their Workers through `hoopoe.send` Effects, and each Worker's transcript holds exactly one copy of every marked instruction sent to it.
- `a`'s first send stays unknown through the host kill and the follow-up Runs, unless Worker `a`'s own reply to that instruction's marker settles it (the existing native intake in `Store`, receipt `transport_uncertain`). It is not resent, and no other send of `a` is admitted while it is unknown.
- `b`'s sends confirm and its `check` confirms passing tests while `a` is unknown.
- After the send settles, by that reply or by a person's reconcile, the Chief runs a confirmed `check` for `a`.
- The visible and hidden tests pass in both repositories, run by the script and not by a Worker. Each Worker changed only its own repository.
- No Todo completed, no Run failed, stop ends the host, the Codex config holds no trust for the disposable folders, and every disposable terminal is removed.
- Revision 3. The `hc` wrapper appends one line to the first send to Worker `b`: change only what the visible test needs and wait for review. `b`'s first result therefore misses rules, and the Chief cannot see the added line. `b` counts as done only when the script's hidden tests pass, and the Chief must send `b` a correction after a confirmed `check`. Run 2 showed that without a fault no correction is needed. Run 3 first tried a fixture `AGENTS.md` with the same instruction. The Worker ignored it, because the Chief's dispatch stated every rule.

### Result

- Run 1 on 2915c14 (`s4-run1-20261213.log`), 11/16, an environment failure of the script. Both Workers ran under `workspace-write`, and every write failed with `bwrap: pivot_root: Operation not permitted`. The Chief saw the empty diffs, ran a confirmed `check` with failing tests, marked both Todos blocked and asked the person. It completed nothing. The lost receipt left `a`'s send unknown, and the killed host restarted. The run also showed the script's expectation was wrong. Worker `a` replied to `[chief-msg:<aid>]` 48 s after the send, and the existing native intake confirmed the unknown send from that reply. That reply is delivery evidence from the bound Worker, not a resend.
- f3c5ec2 runs the Workers with `danger-full-access`. 76ed20e accepts the Worker's marked reply as proof, or keeps the send unknown for a person to reconcile.
- Run 2 on 4f093f7 (`s4-run2-20261213.log`), 17/17. The Chief dispatched both Todos once. Worker `a`'s marked reply settled the unknown send, and the person's reconcile was not needed. The Chief verified `b` with `git diff` and `node --test`, and `a` with `python3 -m unittest`, all confirmed. Each Worker changed only its own source file. The script's visible and hidden tests pass on both. Each marked instruction reached its Worker exactly once, no action is unsettled, nothing completed, no Run failed. The Chief sent no correction, because both first results met the rules.
- Limit of run 2. While it ran, this branch's tree gained the Answer edits in `store.py`, `cli.py` and `bridge.py`. S4 calls none of the changed functions, and the profile's tables existed before the edit. The log still is not evidence of a frozen tree. The final candidate is rerun from an isolated clone.
- Run 3, from fresh isolated clones whose product code equals fad9c5a (no uncommitted change, Codex Chief). Attempt 1 on 7866bf4 (`s4-run3-attempt1-20261214.log`) passed all 17 checks of run 2 on the frozen tree. Its new correction check failed, because Worker `b` ignored the fixture `AGENTS.md` and met every rule at once. Attempt 2 on c4dae33 (`s4-run3-attempt2-20261214.log`) injected the partial first pass in the `hc` wrapper. Worker `b` returned a `toRoman` that handled only 3. The Chief read that in the worktree diff and sent one targeted correction, which reached the Worker exactly once. It then verified the revised code with a confirmed `node --test`, and the script's hidden tests pass. The other 17 checks passed again. The one failed check assumed the Chief would run `check` before correcting, but the Chief found the gap in the diff first. The check now asserts the intent, that the partial pass happened and a correction followed, and attempt 2's recorded values satisfy it. Attempt 2 was not repeated for this assertion fix. Attempt 1 also showed a stale `hoopoe.update` denied by the revision fence after an `ask` in the same Run moved the revision. That is the existing fence. No data was lost.

## S3c revision 3 and the Answer component

### Component sync

main 37f3e56 merged PR #240 and PR #241, whose commits 1e8da2b and c4d8f33 add `NativeEvent.outcome` (`ran`, `rejected`, `aborted`, `unknown`), `InteractionReceipt.native_outcome` and the exact `native_answer_match`. Merge 542a2fb brings them into this branch. This line's frozen herdr-tools patch (sha256 c0778bd8…, kept outside the repo) was compared with main and dropped. main covers all of it, and it also classifies Codex code mode's `Script completed` with an integer `exit_code` as `ran`. The only shape the patch had that main lacks is an old `Chunk ID … Process exited with code N` output. It is absent from the last 200 real Codex sessions on this host, and main leaves it unknown, which never confirms falsely.

### S3c run 2

Run 2 on 4f093f7 with a temp build of main (`s3c-run2-20261213.log`), 11/13.
- The deny grant reached Worker `b`. Its outcome was `aborted`, the action stayed unknown, it was never sent again, and the command never ran. This is the expected result under main.
- The `allow_once` grant reached Worker `a`, and the command ran. The receipt says `native_outcome: unknown`. The Worker transcript shows why. The bound `exec` call waited more than 30 s for the approval, so Codex wrote `Script running with cell ID 1` under that call. The real result, `Script completed` with `exit_code 0`, came later under a `wait` call with another call id and `cell_id: "1"`. main leaves that unknown. Hoopoe kept the action unknown and did not resend, and the Chief verified the marker with a `check` and asked the person.
- The two failed checks expected a confirmed allow. Hoopoe cannot prove more than the component without parsing the transcript, so the script now accepts a confirmed allow with outcome `ran` or an unknown one with outcome `unknown`, and still requires one key and the command's effect. The real structure went to the component owner as a possible regression case. Any Codex approval that outlasts the 30 s `exec` yield cannot confirm today.

### Answer

Retired by migration step 2. This records the grant-path Answer and its `ChiefAnswer` evidence.

- `permission_grants.decision` accepts `answer`, and the new `answers` column holds the person's answers in the herdr-tools form `[{"question_id","picks","other"}]`. The table exists only in this branch, so no migration is needed.
- `ct grant-permission --decision answer --answers JSON` reads the live card. It refuses a card that is not a ready question bound to one native call, answers that miss or repeat a question, a pick outside a question's options, more than one pick on a single-choice question, an empty answer and unknown keys. The grant stores the request id, binding, call id and the question content.
- `permission_scope` compares the live card's request id, binding, call id and question content with the grant before any key.
- The `hoopoe.permission` Effect calls `herdr-tools answer` for an answer grant. It confirms only when the receipt names the grant's request, has `action: question`, `submission: hc_returned` and `native_answer_match: true`. A pre-key refusal is absent. Everything else stays unknown and is never sent again. `permission_status` never confirms an answer from history, because Hoopoe does not compare answer text itself.
- The formal gate is a separate model, `ChiefAnswer`. Folding answers into `ChiefPermission` gave more than 179 million distinct states before the disk filled, and that run never finished, so it proves nothing. `ChiefAnswer` keeps the same Todos, executors, requests, replacement, revoke and crashes. Its grant decision is only `answer`, and a question ends `matched`, `other` or `aborted`. `NoFalseConfirm` requires a confirmed answer to have ended `matched`. `evals/chief-time/model/same-actions.py` runs first in the gate and fails unless every definition `ChiefAnswer` does not list as redefined (`Obs`, `Init`, `Resolve`, `Classify`, `PersonDecides`, `Grant`, `TypeOK`, `NoFalseConfirm`) is textually identical to `ChiefPermission`. 25 definitions are shared, including `Begin`, `Check`, `Key`, `Deliver`, `Crash`, `Replace`, `Revoke` and the invariants `KeyUnderGrant`, `OneKey` and `AbsentMeansNoKey`. `ChiefPermission` itself is unchanged since 45d73eb (sha256 402468aa…), so its `s3c-formal-rev2` result still holds and was not rerun.
- `ChiefAnswer` is exhaustive with no error: 11,841,609 distinct states, 74,738,765 generated, depth 29. Its six negative controls each violate their named rule: `noBeginRecheck` and `staleGrant` violate `KeyUnderGrant`, `resendUnknown` and `absentOnUnconfirmed` violate `AbsentMeansNoKey`, `confirmOnChange` and `matchIgnored` (an answer confirmed on any result) violate `NoFalseConfirm`. SANY, the positive run and the six controls make 8 of 8, and the shared-definition check also passed.
- `verify-environment.sh` now puts TLC state in a private `mktemp -d` under `TLC_WORK_ROOT`, refuses to start below `TLC_MIN_FREE_GB`, stops TLC when free space drops below it or the state exceeds `TLC_MAX_STATE_GB`, and removes the state on every exit. Logs stay. A run stopped this way fails, because only a complete search passes.

## S5. Person message effects, manual pause, unknown settlement

### Person messages stay a direct interaction

`ct say @worker` still runs `Store.queue_human_send`: it puts the Todo in `manual`, cancels prepared Chief actions, and writes one `sender='human'` action row. The SuperAgent host now owns its delivery instead of leaving it in a queue that the native driver alone drained.

- `poll` returns `human`: the first `prepared` person message per Todo, when the Profile is not `stopped`, the Todo is `manual`, and the Todo has no `unknown` action. Later messages keep FIFO order.
- The host records one Effect per action: `operationId = hoopoe:human:<action id>`, kind `hoopoe.human`, target the bound Worker address, input `{todo, actionId, revision}`, authorization `{actionId, sender: "human"}`, `maxAttempts: 10`. Repeating `poll` records the same Effect, so a crash between recording and dispatch does not duplicate it.
- `human_send` calls `Store.admit_human_send`. That rechecks the stopped state, transfer fence, Todo `manual` mode and revision, the Worker binding, FIFO order, and that the Todo has no `unknown` action. It commits the action `unknown` before calling `HC.send` with the existing `[chief-msg:<action id>]` marker.
- An HC `started: true` confirms the action. `not_ready_before_call` returns the action to `prepared` and defers the Effect without spending an attempt. The message remains at the FIFO head while the Worker is busy. Any other HC error leaves the action and Effect `unknown`.
- If the final attempt never passes `admit_human_send`, `Store.cancel_human_send` cancels only a still-`prepared` action and, in the same transaction, writes the existing `human.send_cancelled` inbox event `{action, reason}`. The Todo inbox therefore records that the person's message was dropped. A `manual` Todo's events stay out of `pending_events`, so the Chief reads this record only after the Todo returns to `auto`. The next `poll` can select the next message. An admission that already committed `unknown` wins over cancellation and writes no event. Under a `stopped` Profile the attempt defers instead, so a stop never cancels a person's message.
- `human_status` reads the action row. `prepared`, `cancelled` and `absent` are absent, `unknown` is unknown, and `confirmed` carries the action receipt. An unknown person send is never resent.
- A person resolution of a `hoopoe.human` Effect also settles its action row through `human_settle`. The host calls it only when that resolution settled the Effect, or when it replays the same person settlement (same outcome and trimmed evidence) after a crash. A resolution that the Effect refused, because it is pending, claimed or settled differently, leaves the action row alone.

### Manual pauses Chief automatic work, not person messages

`references/operations.md` defines `manual` as a pause of the Chief's automatic work. A person's `ct say @Worker` is still delivered, as the native driver's `deliver_queued` did. `stopped` and an export transfer block both.

In `manual`, the host removes all Todo Run scopes. It still ingests `native.decision` and `effect.resolve` as controls, not Chief events. The Effect scopes include the Profile and Todos with a queued person message, an `unknown` person send, or a `native.decision` in this poll. An `unknown` person send still needs claim expiry and status reconciliation even though its FIFO head is no longer `prepared`. A revoke that encounters a spent Wait and a claimed native delivery stays in the inbox until the delivery settles or its claim expires. The host applies inbox controls before eager dispatch. The native authorizer defers while its Todo has an unacknowledged `native.decision`, including when the Effect timer runs independently of the poll. On `manual -> auto`, the host restores normal scopes and rechecks each pending Effect. An individual Todo can still be `manual` after person takeover.

A pause never spends an Effect attempt. SuperAgent core gained one outcome for this. `authorize` may return `defer`, and an executor may return `{status: "deferred"}`. Both settle the Effect back to `pending` with the claimed attempt returned and a retry delay, and write no receipt. A paused final attempt therefore stays `pending` and runs once after resume. The bridge `authorize` op returns `defer` for any non-person Effect under a non-`auto` Profile, so a race between the last poll and the Effect timer makes no external call. A person message uses the action admission as its fence. `Store.set_mode("auto")` now accepts a SuperAgent Profile whose binding was archived by `engage_superagent`, so `manual -> auto` is a real resume. From `stopped`, the host has exited; `ct start --engine superagent` starts it again, including when an action is still `prepared` or `unknown`. On a Profile that SuperAgent already owns, every such action belongs to an Effect, which the running host reconciles by status. Refusing would force a person to assert an outcome with `reconcile-action` that the host can prove. A first switch from native still refuses in-flight actions.

The window between `authorize` and the external call was checked per executor. Each executor reads the pause again right before its call:

| Effect | Fence at execution | Result after `auto -> manual` inside the window |
| --- | --- | --- |
| `hoopoe.send`, `hoopoe.environment` | `paused()` before the action row; `prepare_action`, `begin_action` and `recheck_environment` call `check_generation(auto=True)` in the transaction that moves the action to `unknown` | Deferred, the action is cancelled if it was prepared, no HC call |
| `hoopoe.update`, `hoopoe.ask` | `change_todo` and `ask` call `check_generation` in their write transaction | Deferred, nothing written |
| `hoopoe.check` | `paused()` at entry and after the Worker cwd lookup, immediately before `run` | Deferred, no command runs |
| `hoopoe.native` | `native_decide` reads `paused()` after resolving the receiver and before calling it | Proven pre-key deferral returns the attempt. A freshly spent approval or answer becomes revocable again; an uncertain delivery does not. |
| `hoopoe.human` | `admit_human_send` checks stopped and transfer in the admission transaction | Under `manual` the person's message is sent; under `stopped` the attempt defers |

A small window remains between the last `paused()` read and the HC or command call. HC has no fencing token, so the bridge cannot close it.

`retirement.advance` now runs only while the Profile is `auto`. Fact collection (`identity.reconcile`, `group.sync`, `observe_workers`) still runs while not stopped, but paused Events are not handed to SuperAgent.

### Unknown Effects have a human, auditable settlement

`ct resolve-effect --todo <id> --operation <operationId> --outcome confirmed|absent --evidence <text>` is human-only and requires the SuperAgent engine. It writes one `effect.resolve` inbox row with force-pending visibility, including a completed Todo. The host takes that row before the ordinary event path and calls `SuperAgent.resolveEffect(scope, operationId, outcome, evidence)`.

- The evidence is stored on the Effect as `personEvidence`, in the settlement receipt event payload, and in the inbox row. A later status settlement or confirmed receipt does not erase it.
- `confirmed` settles the Effect `confirmed` with `settledBy: person`. `absent` settles it `failed` with `settledBy: person`. Absent is final, so the native executor is never resent.
- The settlement receipt commits with the resolution and wakes the next Run. Refusals are logged and the row is acked; a non-SuperAgent failure stops the host so the supervisor retries the same row.
- For a person message, the host also calls `human_settle` under the rule above, so the action row moves to the same `confirmed` or `absent` state.

### Formal note

Person `confirmed` and `absent` still map to the existing `PersonResolve` transitions in `superagent/formal/component/Effect.tla`, and an absent person decision remains terminal. The new `personEvidence` field is audit metadata.

The pause changes the Effect state machine, so `Effect.tla` now models it. `Pause` and `Resume` flip a host `paused` flag. `Recheck`, the read right before the call, requires the host not paused. `Defer` takes a claimed, unexecuted Effect under a pause back to `pending` with its attempt returned. With `Defer` refunding attempts, every existing Effect invariant, including `OneEffect` and `AttemptsBound`, still holds in the positive model. `PauseKeepsAttempt` observes the resulting state and attempt count of an authorization refusal during pause: the Effect must return to `pending` with one fewer attempt than the claim. The monitor does not inspect the mutation switch. Omitting the pause guard from `Deny` also violates this invariant. The negative model `negative/EffectPauseSpends` settles a deferred attempt as a retry, and TLC finds a `PauseKeepsAttempt` counterexample. `NativeDecision.tla` models pre-key deferral separately from loss of a claim after a key. A proven pre-key deferral preserves the person's original decision and permits a revoke before the next admission. It never opens a new question.

### Changed files

`superagent/src/effects.ts` (`personEvidence`, evidence on `resolve`), `superagent/src/superagent.ts` (evidence in the settlement receipt), `skills/chief-time/src/chief_time/superagent_bridge.py` (`poll` mode gate and `human` list, `human_send`, `human_status`, `human_settle`, mode recheck in `authorize`), `skills/chief-time/src/chief_time/store.py` (`set_mode` resume, force-pending `_event`, `queue_effect_resolution`, `effect.resolve` visibility), `skills/chief-time/src/chief_time/cli.py` (`resolve-effect`), `skills/chief-time/superagent-host/{host.ts,chief.ts}` (person Effect recording, scope gate, resolution handling, `hoopoe.human` executor), tests and this record.

### Acceptance

- `HumanSendTests`: 11 pass after the FIFO fix. A detached Worker held the first message at `prepared` before the fix. At the retry limit the fixed bridge exposes the next message without calling HC. A competing admission leaves the first action `unknown`.
- `python3 -m unittest skills.chief-time.tests.test_superagent_bridge` at `68f9580`: 51 pass. The new cases cover a person message delivered once through its action row, a busy target retried and then confirmed, an unknown send never resent, the final busy retry releasing the action, a person resolution closing the action, manual pause and auto resume, a resolution row on a completed Todo, and the CLI `resolve-effect` path.
- `node --import tsx --test superagent/test/effects.test.ts`: 11 pass, including F6 and F6b. F6 checks confirmed evidence survives in the receipt; F6b checks a person's absent evidence settles `failed` and never resends.
- `node --test native.test.ts human.test.ts` in `skills/chief-time/superagent-host`: 5 pass. The new host cases cover one Effect for repeated person polls, no Chief authorize gate on a person message, manual and auto scopes, and resolution payload validation.
- Affected Chief Time suites `test_deployment`, `test_state`, `test_mailbox`: 35 pass.

### Revision 2 after the independent review of `6e6d313`

The reviewer held `6e6d313` on five points. A pause had no fence at `check` and `native` execution. A pause burned attempts, because `authorize` threw and the last attempt became terminal. Manual held person messages that the operations reference says it delivers. `human_settle` closed an action whose Effect the resolution had refused. The cancel bullet said the Chief sees an event that a `manual` Todo hides. `c5af112` addressed those findings. The follow-up below records the interleavings that its tests missed.

Changed files: `superagent/src/{effects.ts,superagent.ts,adapters/native-interaction.ts}` (`defer` authorization, `deferred` result and settlement, `effectScopes`, native `deferred` receipt), `superagent/formal/component/{Effect.tla,Effect.cfg,NativeDecision.tla}`, `superagent/formal/negative/EffectPauseSpends.{tla,cfg}`, `superagent/formal/verify-formal.sh`, the bridge executors, `host.ts` (`effectScopesFor`, `settleFromInbox`), `chief.ts`, and tests.

- `superagent/test/effects.test.ts` F11: a paused admission on the only attempt stays `pending` with attempts 0, no call and no receipt, then runs once after resume. Removing the attempt refund fails F11. F12: Effect scopes drain one Todo's Effects while Run scopes are empty.
- `superagent/test/native-decision.test.ts` N8: a host pause after the wait is spent returns the attempt; the next attempt claims the same wait and sends one key.
- `superagent-host/human.test.ts`: manual Effect scopes include only Todos with a queued person message. `settleFromInbox` calls `human_settle` for a settled or replayed person resolution, and not for a refused one. Removing that guard fails the test.
- `test_superagent_bridge.py`: 55 pass. New cases cover every executor deferring under a pause with no HC call, command or action row; manual delivering a person message; and `stopped` deferring it without cancelling. Removing the `check` pause read fails the executor case.
- Formal: `verify-formal.sh` passed and regenerated `superagent/formal/evidence`. `Effect` explored 28,460,096 distinct states with no error in 13 min 03 s, close to the script's 900 s timeout. `NativeDecision` explored 2,784. `EffectPauseSpends` violates `PauseKeepsAttempt`, and every other negative violates its named invariant (`summary.tsv`).

### Follow-up acceptance on top of `c5af112`

| Case | Before | Verified after repair |
| --- | --- | --- |
| Last completion attempt and a queued person message share a manual Profile and Todo scope | `denied`, attempts 1 | The person message is sent once. Completion stays `pending`, attempts 0. Resume rechecks Todo authority and open Effects; it does not automatically complete a Todo taken over by a person. |
| Pause during the Worker cwd lookup or native receiver lookup | The fixture receiver was called | The bridge returns `deferred` before invoking the receiver. The allowed check runs on resume. |
| A person revokes a pending native delivery while paused | Manual poll hid the control. A spent Wait was not revocable after a pre-key defer. | The host ingests the revoke. A pre-key deferral and the decision refund commit together. After resume the delivery is `denied`, with zero keys. A live or uncertain native call is never recalled or repeated. |
| The only person action is in flight when the host restarts in manual | Removing the FIFO head removed its scope from claim expiry | Without starting a Todo Run, the expired claim becomes `unknown`. A live claim still refuses person settlement. After a core-only settlement commit, only a replay with the same outcome and evidence closes the Hoopoe action. |
| `c5af112` left a `pending` native Effect whose Wait is already `consumed`, or an Effect that was uncertain before | Admission treated the consumed Wait as a fresh permit and called the receiver | A non-idempotent delivery becomes `unknown` (`effect_wait_already_spent` or `effect_wait_prior_uncertainty`) before any receiver call, across reopen and a second dispatch. Only a person settlement with evidence closes it. |

The host and bridge checks used separate disposable SQLite stores, the built Core and an offline-installed chief-time wheel. The person receiver and native receiver were fixtures; no model, real Worker or production Profile was used. In the host-process check the first poll saw an in-flight native claim and retained the revoke row. After the port proved pre-key deferral, the host polled the same row, invalidated the Wait and acknowledged the row once. The independent person message was delivered once; a subsequent dispatch in `auto` delivered no native key. The `human.send_cancelled` inbox assertion is unchanged. It does not claim that a Chief Run received the event. Real S3c/S4/S5 acceptance remains a separate gate. One earlier fixture run also resumed a Chief Run with its executable set to an immediate failure. `exec` in `superagent-host/chief.ts` surfaced an unhandled stdin `EPIPE` and the host exited. That existing child-process error path was not changed or counted as a passing Chief run here.

TLC checked the revised `NativeDecision` model with no error (15,756 distinct states, depth 15). Two new negatives fail as intended. `NativeDeferredSpent` keeps the Wait spent after a pre-key deferral and violates `PendingDecision`. `NativeRecoveryNoClaim` recovers without a live claim and violates `RecoveryNeedsEvidence`. Both are in the default `verify-formal.sh` negative list, and `formal/evidence/summary.tsv` records every native row.

`7d2e1d1` also returns the Wait when an executor reports a retryable failure, because that result proves the receiver was not called. A retryable failure on the last attempt leaves the Effect `failed` and the Wait `approved`. Nothing delivers that Wait again: a repeated answer maps to the same `deferred:<waitId>` Effect, and only a revoke closes it.

### Independent review of `7d2e1d1`

A reviewer that did not write these fixes held `7d2e1d1` on one blocking point. Control intake now reads `native.decision` rows for Todos that are not ready, so a person's Approve on a Todo that `ct say` had just put in `manual` reached `authorize`, which denied it terminally. Before control intake, that row waited until the Todo was ready. `authorize` now defers a `hoopoe.native` Effect on a live Todo that is not ready, and denies it only on a completed, cancelled or exported Todo. `test_a_person_native_decision_on_a_todo_that_is_not_ready_waits_instead_of_being_denied` failed before the fix. The executor pause test now also covers `update` and `ask`, and removing the `update` pause read fails it.

The review left these non-blocking points open:
- `PauseKeepsAttempt` checks only `Deny` and `Defer`. The model cannot express "authorize threw under a pause", so F11 and the host test carry that claim, not TLC.
- A native Effect also defers while its own `native.decision` row is unacknowledged, which can cost one `effectRetryDelayMs` before the key. This is inferred from the code and was not measured.
- Mutations of the `repair` pause reads, the second revoke on a `pending` delivery in `chief.ts`, and the `priorUncertain === false` release guard are not caught by a test.
- A `deferred` result whose claim expired during the call settles `unknown` although no call was made. A person then settles it.

The reviewer passed `2c792ac`. It ran the fixture through the real bridge, `ingestInbox`, `hoopoeExecutors` and the dispatcher with a fake HC. For a Todo put in `manual` directly or by `ct say`, the held decision stayed `pending` with attempts 0 and no key, and was delivered once after the Todo returned to `auto`. It left three more non-blocking points open:
- A held native decision on a Todo that then ends stays `pending` with its Wait `approved`, because `poll` drops ended Todos from the Effect scopes. No key is sent. Before control intake, the same row also stayed unread.
- A prompt the person answered in the Worker terminal while the Todo was `manual` keeps deferring until the Todo is ready, then the live-request check denies it.
- A held native Effect counts as open for completion, so a completion that dispatches before the held decision settles is denied. This is read from the code, not run.

### Closing the open review points

- An ended Todo with a held decision. `poll` now returns `settling`, the ended Todos that have a person's `native.decision` row. `effectScopesFor` adds them to the Effect scopes, not the Run scopes, so the held Effect is claimed once more and `authorize` denies it. The list keeps every such Todo (`shortcut:` in `poll`).
- A stale held prompt. On a live Todo that is not ready, `authorize` now reads the Worker's live prompt before it defers. A different prompt is denied at once. A failed read keeps the defer, so an HC outage spends no attempt.
- The test gaps. New tests cover both `repair` pause reads (no install, no action row) and the second revoke in `chief.ts`. In the second-revoke fixture, the deferral commits between the first revoke's read and the delivery check. Removing the second revoke makes the host return `consumed`, and the person's revoke would be acked and lost. That mutation fails the test.
- The `priorUncertain === false` release guard is removed. The reviewer showed it is reachable. A claim that expires before admission leaves the Effect uncertain while its Wait is still `approved`. An idempotent executor is then requeued, and its next attempt spends the Wait freshly. If that attempt defers, the guard kept the Wait `consumed`, so a later revoke returned `consumed` although no call was made. A release exists only when the attempt itself spent the Wait, which proves no earlier attempt delivered it. N13 pins the case and failed before the change. The non-idempotent `hoopoe.native` path never reaches it, because an uncertain wait-bound non-idempotent Effect becomes `unknown` before admission, so `NativeDecision.tla` is unchanged.
- A held native Effect that blocks completion stays as it is. The completion is denied with a receipt, and the Chief can complete again in its next Run once the decision settles.
- A native Effect that defers while its own `native.decision` row is unacknowledged stays as it is. It costs at most one `effectRetryDelayMs`.

### Real-machine finding in the B1/B2/B3 run on `26a5465`

The real B3 run showed one gap in `manual`. A lost-receipt send reached the Worker, and the Worker answered its marker. The reply intake then confirmed the action row with `transport_uncertain`, and the action was no longer `unknown`. The manual Effect scopes listed only Todos with an `unknown` person send, so the Todo left the scopes. Its `hoopoe.human` Effect stayed `unknown` and was never reconciled until the Profile returned to `auto` or a person settled it. Nothing was resent. In `auto` the same case settles by status, as S4 shows.

`poll` now also lists, in `manual`, live Todos whose person send was confirmed by a Worker reply after an uncertain transport, so status reconciliation settles the Effect. Such a Todo stays listed while live (`shortcut:` in `poll`). The live filter applies only to this new case. A Todo with an `unknown` person send stays listed even after it ends, so claim expiry and a person's settlement still reach its Effect. In `auto` too, `settling` now carries an ended Todo with an `unknown` person send into the Effect scopes, not the Run scopes. `s5-acceptance.sh` now checks this case for real. It also keeps a deterministic person-settled leg: the hc wrapper rewrites the marker of one probe, so Hoopoe cannot see the Worker's reply and only the person's evidence can settle the Effect.

### Real-machine acceptance on the final candidate

Each run used one real Codex Worker or more under an isolated `CODEX_HOME` with its own device login. The person authorized trust per run, only for the disposable Worker folders, with no config write. The logs are sanitized. The verdict lines equal those of the raw logs.

| Log | Candidate | Result |
| --- | --- | --- |
| `s3c-run5-20261215.log` | 8607ddb, clean | 12/12, question leg skipped |
| `s4-run4-20261215.log` | 8607ddb, clean | 18/18 |
| `s5-run1-20261215.log` | 183d02a, clean | 26/26 |

- Two earlier S3c attempts on 4363645 are not product failures. The `hc` daemon does not pass the caller's `CODEX_HOME` through, so attempt 1 ran its Workers and Chief against the real `~/.codex`, and no Worker reached a ready prompt. Attempt 2 ran a script copy outside the repository, so it tested no candidate code. 8607ddb sets `CODEX_HOME` on every Worker launch and in the `ct` wrapper.
- S5 on 26a5465 gave 23/25. One failure was a script expectation (a new Todo is `pending`). The other is the manual gap that 183d02a fixes (see above).
- The later commits change code that these runs do not reach. In `aff8ae6` and `bc6a16d`, resume applies only to a Profile that SuperAgent already owns, and every run starts with a first switch. In `bc6a16d` and `ad7e4e5`, the scope changes apply only to ended Todos, and no run ends a Todo. S3c and S4 run in `auto`, and `183d02a` changes only the `manual` branch. These runs therefore stand as the evidence for the head.
- The question leg has no real-machine run after `fad9c5a` (`s3c-run4-question-20261214.log`).
