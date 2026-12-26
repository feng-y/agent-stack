# Driving delivery on the SuperAgent engine

Status: decided 2026-12-21, see [Decision](#decision). Phase A steps 1 and 2 are implemented.

Scope: item 4 of phase A of the A → B plan (see [Decision](#decision)): the event-driven Pipeline. Replies, Answer/Approve and receipts (item 3) and hc Worker retire (item 5) are separate PRs.

Rule: [mechanism first](../../AGENTS.md#核心机制先选实现再写代码) and [supervision acceptance](../../evals/chief-time/SUPERVISION-ACCEPTANCE.md). The CLI engine is being deleted; SuperAgent becomes the only engine.

## What runs today

- **Plan creation needs the operator.** `ct native-pipeline` runs one `_step` (`--wait` defaults to 0, `cli.py:649`) and writes the plan marker `native-pipeline:<todo>` (`native_pipeline.py:81-114`). Nothing else creates a plan (`native_pipeline.py:608`).
- **A fixed-interval timer advances the plan.** `supervision.ts:52-64` keeps the SuperAgent timer `hoopoe.followup` (every 3 s or 60 s, `followup.py:35-38`). Its `control` handler calls bridge `pipeline_followup`, which calls `native_pipeline.resume_plan` (`followup.py:167`). Each call reads the native host's `state` and advances at most one stage.
- **The receipt exists but nobody is told.** The native host persists every turn event in `runtime_event` with a sequence number (`core/src/native/host.ts:603-622`), including `settled` (`claude.ts:69`, `codex.ts:47`). Readers fetch them by cursor. The host pushes nothing.
- **`native_pipeline._step` is a deterministic stage machine** with its own state in `inbox` markers: dispatch rows, verdicts, repair requests and `pipeline.native_verified` receipts (`native_pipeline.py:19-401`). It drives Development, local Review, opening the MR, formal Review and repair.
- **Merge is already a SuperAgent Effect** (`hoopoe.pipeline` op `merge` → `delivery.merge`, fenced by `pipeline.guard_merge`). Multica is entered only through operator commands.
- **The SuperAgent Chief starts only native Workers.** Its `dispatch` action becomes a `hoopoe.dispatch` Effect (`chief_dispatch.py`): the first one creates the Todo's worktree and native session, a later one continues that session. Its `open_mr` action becomes a `hoopoe.open_mr` Effect (`chief_mr.py`): under a person's `grant-mr` it pushes that worktree's commit and registers one GitLab MR. HC Worker launch exists only in the CLI engine (`ct launch`, association in `reconcile_launches`).
- **Dead path.** `host.ts:65-75` handles `delivery.reconcile` in scope `{module:'hoopoe'}` and calls `resume_review`. The only timer that reached it (`hoopoe.delivery`) is cancelled at `supervision.ts:53`.
- **Only timers reach `control`.** `run.ts:349-352` routes an event to the model-free `control` handler only if it is `timer.due`. Any other event starts a Chief Run.

What breaks the acceptance rule: a settled turn waits up to one timer interval before anything reads it. SUPERVISION-ACCEPTANCE line 7 requires the real receipt to drive progress, with the timer only checking.

## References

### Orca (`/code/3p/orca` at b9f7d01b3b4)

- **An LLM decides each step.** The coordinator starts Workers and ends its turn; "Orca wakes you"; never poll (`skill-guides/orchestration.md:58-61,88-91`). A Run "never schedules or places workers" (`docs/site/content/docs/cli/orchestration.mdx:31`). The task DAG only moves dependents from pending to ready (`task-store.ts:209-234`).
- **A turn ending is pushed as durable mail.** Mail is stored, then delivered when the recipient settles; a refused delivery arms a one-shot recheck (`mailbox-pointer-delivery.ts:37-78`, `terminal-wait-settlements.ts:79-136`). A Worker that stops without `worker_done` produces an `escalation` to the coordinator (`worker-turn-stop-report.ts:178`).
- **External waits are one-shot, event-fed, with a deadline.** `watch-pr` arms a single wait on CI, review and merge events, deadline 2 h by default (`automation-watch-pr.ts:11-27`). On wake, re-read the PR fresh. The old automatic PR waker is inert (`bot-pr-events.ts:1-3`).
- **Effects are receipt-first.** A request id per mutation; a pending receipt after restart returns `operation_unknown`; a terminal prompt "will not be sent again" (`orchestration-mutation-executor.ts:208-218`). A Worker start cut by a restart settles as `start_unknown` (`restart-cut-worker-start.ts:20-35`).
- **Retired:** an in-memory Coordinator that polled the inbox every 2 s (`coordinator.ts:34,105-111`). No written rationale exists in the repo.

### Durable workflow engines

A workflow is deterministic code. Activity completions and signals wake it, and timers exist only for timeouts. This is the shape AGENTS.md names for "持久计时、回执和重试". Hoopoe already uses SuperAgent Effects and Timers for these parts. SuperAgent has no workflow or step abstraction (`superagent/src/index.ts`).

### Where they agree, and where they don't

| Question | Orca | Workflow engine | Hoopoe today |
| --- | --- | --- | --- |
| Who advances a stage | LLM | Deterministic code | Deterministic code |
| What wakes it | Durable event (mail, one-shot wait) | Durable event (completion, signal) | Fixed-interval timer |
| Timers | Deadline only | Timeout only | The driver |
| Unknown effect | Never resent | Activity retry policy | Never resent (`native_pipeline.py:226-229`) |

Both references agree on the wake: a durable event, with the timer only as a fallback. They disagree on who decides. That disagreement is the decision below.

## Options

Shared by both options:
- **Receipt push.** The native host offers a long-poll `wait` op (block until `sequence > after` or a timeout). Orca's precedent is its held 70 s poll (`connector-cloud-contract.ts:56`). One reader per active native Worker submits a SuperAgent event `native-turn:<task>:<turn>:settled` (deduplicated by event id) when a turn settles. The `hoopoe.followup` timer stays as the fallback check, with its interval raised from 3 s to a deadline.
- **Gates stay deterministic.** Typed stage receipts (`pipeline_proofs.attest`), `pipeline.guard_merge`, the exact-SHA verdict `REVIEW-PASS <sha>`, and the same-MR recheck are acceptance checks, not drivers. Orca has none of these because it has no merge stage. They are Hoopoe's business policy.

### A. Event-driven deterministic stage machine

The settled event goes to a model-free handler that calls `resume_plan`. The SuperAgent Chief starts a plan with a new `hoopoe.pipeline` op `start`, replacing `ct native-pipeline`.

- SuperAgent Core change: a Host-only entry, `submitControl(scope, event, control)`, puts any event on the control lane. This is generic: any consumer can route a receipt to a deterministic handler. Today `run.ts:349-352` allows only `timer.due`, and it trusts event fields that any caller of `submit` can set.
- Hoopoe change: plan start op, receipt reader, delete `host.ts` `deliveryControl` and the `resume_review` path.
- Keeps `native_pipeline._step` and its 13 tests (`test_native_pipeline.py`).
- Cost: it keeps a second state machine (inbox markers) next to SuperAgent's Effects. The boundary rule asks for an exit path. Candidate exit: a generic SuperAgent step-workflow component, if a second consumer needs one.

### B. Orca-aligned: the Chief decides each step

The settled event wakes the Chief Run. `_step` is split into Effects that the Chief calls: `hoopoe.dispatch` (submit one turn to a native Worker; the receipt is the host turn; unknown is never resent), `hoopoe.open_mr` (`delivery.open_candidate_mr`), and the existing `pipeline` ops. For forge facts, the Chief arms a one-shot follow-up with a deadline and re-reads fresh on wake.

- One state machine: SuperAgent Effects plus Hoopoe's business facts.
- Cost: large change. One model call per stage. The review → repair loop becomes Agent judgment instead of a fixed budget. Rewrite of the 13 native pipeline tests and `test_task_feedback` repair tests.

## Counterexamples

Each must fail on the wrong design and pass on the right one. Both options must pass all of them.

1. **Receipt, not the timer, advances.** Fallback interval 60 s; a Development turn settles at t. The stage is recorded within the event-processing delay of t, not at the next tick. Report receipt-to-stage time from real event and settlement times. Today's code fails this.
2. **Replay advances once.** The settled event is delivered, the host restarts before the ack, and the event is delivered again. One stage receipt, one Review dispatch.
3. **Same batch.** The fallback timer and the settled event are claimed in one batch. The receipt is applied first; the timer starts no second dispatch.
4. **Stale receipt.** A settled event for a superseded dispatch (an earlier repair round) arrives late. No stage change; unrelated timers are not cancelled.
7. **Wrong stage or task.** A settled event names a turn of another Task, or a stage that is not the current one. No state change.
8. **Stale candidate.** A Review turn passes candidate SHA A after a repair produced B. The pass does not certify B, and no MR is opened or merged for A.
5. **Lost first dispatch.** The host restarts while a Chief dispatch creates the worktree, or before it submits the turn. The native host withdraws that turn and refuses its late submit. The next dispatch finishes or rebuilds the same worktree, and exactly one Worker starts.
6. **Lost dispatch.** A dispatch row exists and the host has no turn. The pinned host withdraws the turn id, so a late submit is refused, and Core dispatches under a new id. While that host cannot answer, the state stays `waiting_native_receipt` and nothing is resent (`native_pipeline.dispatch_status`).
9. **Forged control event.** Application code calls the generic `submit` with `source:'control'` and `payload.control`, or with a forged `timer.due`. The event starts a Run, and the control handler is not called.

## Decision

Decided by the user on 2026-12-21. Do A first and complete the real 1c acceptance. Then do B: move stage choice from the deterministic handler to the Chief. Both phases share one set of events, Effects, receipts, revisions and idempotency keys. A second state machine is not allowed.

- A keeps the 13 tested stage semantics of `native_pipeline` (`test_native_pipeline.py`).
- The settled turn is the only event that advances a stage. A timer is only a deadline or fallback check. No fixed wait stands in for a settled receipt.
- No execution state is guessed from a timer, a screen title or a cwd.

So A, as written above, changes. `_step` keeping its own state in `inbox` markers would be that second state machine. In both phases:

- **The decider is the only thing that changes.** It reads facts and returns `EffectIntent`s. In A it runs in a model-free `control` handler. In B the Chief Run returns the same intents through its `pipeline` actions.
- **Effect state lives only in SuperAgent's EffectStore.** Intent, claim, receipt, unknown and the status probe all live there.
- **Business facts stay Hoopoe's, each with one owner.** These are the plan config, `phases`, `pipeline_stage_receipts`, `delivery_targets` and `delivery_reviews`.
- **Gates validate both deciders the same way.** These are `pipeline_proofs.attest`, `pipeline.guard_merge` and the exact-SHA verdict.

### Effects

| Kind | Does | Receipt | `status` probe | idempotent |
| --- | --- | --- | --- | --- |
| `hoopoe.dispatch` | Submit one turn to a native Worker: a Pipeline stage turn (development, local-review, review or repair) in scope module `hoopoe-followup`, or the Chief's own text in `hoopoe`. | Host turn id and epoch | The pinned host shows the turn, or withdraws its id and refuses it from then on (`absent`); no host leaves it unknown, and so does another host unless a person recorded that no Worker of the pinned one is running | false: unknown is never resent. A withdrawn turn is dispatched under a new id, at most three times |
| `hoopoe.open_mr` | `delivery.open_chief_mr`, once per commit the Chief decided on, under a person's grant. Core's Pipeline calls `delivery.open_candidate_mr` itself, without an Effect. Both share the push, the creation and the registration. | MR iid, head and base | Forge readback by source branch. The ledger row in `actions` records whether it was pushed; 150 s after a push that left no MR the probe pushes once more, if the grant and the commit still stand. A refusal, a closed MR or an MR at another commit is `absent` with that reason | false |
| `hoopoe.pipeline` (exists) | phase, review, merge, reconcile | existing | existing | true |

### Events

- `native-turn:<task>:<turn>:settled` comes from the native host long-poll reader.
- `effect.<state>` comes from SuperAgent on every settlement (`superagent.ts:120-130`).
- The fallback timer `hoopoe.followup` checks only; it decides nothing.

### What happens to each `inbox` marker

| Marker | Today | Becomes |
| --- | --- | --- |
| `native-pipeline-dispatch:*` / `pipeline.native_dispatch` | dispatch fence and receipt | `hoopoe.dispatch` Effect |
| `pipeline.native_repair_requested` | repair decision | stays: Hoopoe's decision fact, written once; the repair turn it starts is a `hoopoe.dispatch` Effect with role repair |
| `pipeline.native_verified` | duplicates the stage receipt | deleted; `pipeline_stage_receipts` and `phases` stay |
| `pipeline.native_review_verdict` (rejected) | verdict | a typed stage receipt with outcome rejected, alongside `delivery_reviews` for a formal Review |
| `pipeline.native_local_review` | local Review receipt | a typed stage receipt `local-review` |
| `native-pipeline:<todo>` checkpoint | derived state | derived from Effects and receipts; since step 2 it also holds the Worker observation the last step saw |
| `native-pipeline:<todo>` config, `direct-runtime:<todo>` lane | plan and exclusivity | stay as Hoopoe's plan fact, one row |

Readers to migrate: `pipeline.py:215-299`, `task_feedback.py:64-161`, `web_api.py:574`, `store.py:1804`.

### Generic SuperAgent changes

- The control lane trusts only a field on the stored record, `EventRecord.control`. Only `submitControl` and timer delivery for a timer with `control` write it. Generic `submit` drops a `control` key from the event, so an application event never reaches the lane, whatever its `source`, `kind` or payload.
- The native host's long-poll reader belongs with whatever owns the native host. See the open question below.

## Order

Phase A:

1. Receipt push. Native host `wait` op, reader, settled event, and the Host-only `submitControl` entry in SuperAgent. The fallback timer becomes a deadline. Counterexamples 1-4, 6, 7 and 9.
2. `hoopoe.dispatch` Effect and the deterministic decider. Migrate the dispatch marker and delete it, with all its readers. Counterexamples 2-4 and 6-8 again on the Effect path.
   Done. Old-engine dispatch rows are not read: an in-flight old dispatch is not migrated. The repair marker stays (decided 2026-12-21): it records a decision before any dispatch exists, and Python only reads Effects, so it cannot become one. A native Pipeline now runs only while the Profile is in auto mode; in manual mode `ct native-pipeline` fails with a Conflict.
3. The Chief's own `hoopoe.dispatch` and the `hoopoe.open_mr` Effect. Counterexample 5.
   Done.
4. Plan start from the SuperAgent Chief. Then delete `ct native-pipeline`, `host.ts` `deliveryControl` and `resume_review`, under the condition below.
5. Real 1c acceptance on SuperAgent with Claude and Codex Workers.

Old entry points (`ct native-pipeline`, `host.ts` `deliveryControl`, `resume_review`) are deleted only after their callers are confirmed gone, migration is done and the regressions pass.

Phase B, only after the 1c real-machine run passes:

```text
settled turn → wake the Chief → StageDecision → Hoopoe validates → Effect → receipt
```

The Chief changes no state. It returns a structured `StageDecision`:

| Field | Meaning |
| --- | --- |
| `taskId`, `taskRevision` | The Task and the revision the decision was made against |
| `candidateIdentity` | Candidate SHA and, when bound, the MR |
| `currentStage`, `nextStage` | The stage transition requested |
| `evidenceRefs` | Stage receipts and Effect receipts the decision relies on |
| `reason` | Why |
| `requestedEffect` | The `EffectIntent` to run |

Hoopoe checks stage legality, authority, evidence, idempotency and the owner gate, and makes the final write. The deterministic decider is then deleted. Counterexamples 1-9 pass unchanged. A boundary question about B stops at a design gate with evidence.

Native host retire is not in this design. First prove, by real process runs or official documentation, whether a `claude -p` Worker and a Codex app-server Worker stay alive after acceptance. A one-shot Worker gets close or archive. Only a persistent session gets retire.

Open question either way: the native runtime host (`hoopoe/core/src/native`) runs Claude and Codex for any consumer. By the boundary rule it may belong to SuperAgent. This design does not move it.
