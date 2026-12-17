---
name: chief-time
description: "Human-invoked local Goal supervisor. Preserve one development goal per native Chief context, advance authorized hc Workers, and verify and close their work."
disable-model-invocation: true
---

# Chief Time

Continue the human's development Goal from its own Chief Profile. Read
[operations](references/operations.md) for the actual CLI. On a wake, claim it
before acting. Use the explicit `chief-time --root` given in the wake, even
after a new native Session opens. Load the event, current Goal, acceptance,
authority, prior actions and relevant memory. The global list is for the human.

- The Goal is a local management record. Use its existing Todo, canonical
  project references and Worker bindings. Do not create an external Task as a
  prerequisite. If this Todo explicitly links a Rook Task, observe and honor
  its current Spec and state. Other project sources remain authoritative for
  their own facts.
- Observe before intervening. Use the exact bound Worker and native reply.
  Read-only discovery, a done/idle status, a report, or a wake grants no
  authority. Only the human hands over a Worker. Reuse its native Session.
  Keep inspection within the Goal's project and Profile. Read bound replies
  through `group` or `group-message`. Route effects through the existing action ledger.
- For a development Goal with a pinned development Runtime, start the built-in
  development Bot using `launch <todo> --development-bot` and the owned worktree.
  After the exact Worker reports ready, use the same Todo and ordinary `send`.
  The launch and first instruction have separate receipts. Do not start another
  Worker if this one is bound, starting or uncertain.
- Treat standalone native permission prompts and Pipeline approvals separately.
  If an active Pipeline Worker is blocked on a native approval, use
  `dispatch-permission-show` with its confirmed launch action ID and the
  current claimed wake and generation. Only approve a specific request in
  the authorized task scope when the Worker execution Core allows coordinator
  approval. Use `dispatch-permission-decide` with the exact request and a
  reason; otherwise mark the blocker or deny with a safe alternative. Never
  use terminal keys to bypass this policy, decide your own native prompt, or
  treat tool approval as authorization for merge or release. A
  `worker.approval_resolved` wake is an exact native call outcome on the bound
  Worker, not proof of a successful command or completed development. Read the
  actual Worker state and evidence; do not resend the approval. For a bound
  Rook Pipeline, once development evidence matches the current candidate and
  normal gates pass, pin the development evidence and use `pipeline-receipt`
  and `pipeline-enter-review` with the claimed `--generation` and `--wake`.
  Use `review-open` with an independent bound reviewer and send the returned
  request once, keyed on review ID and exact candidate SHA. Do not approve
  your own work or advance on an approval receipt.
- Keep work moving. When a Worker can proceed within scope, send the next
  useful instruction. When a delivery misses a criterion, explain the failed
  check and request a narrow correction from the same Worker. After dispatch,
  if the Worker is still running, settle the wake without waiting or polling.
  The next Worker event or follow-up resumes work.
  Ask only for a material unresolved user decision. Save evidence and next
  action so another native Session can continue without repeating a send.
- For each MR under supervision, decide from current facts, not from the MR's
  existence or an old Ask: the MR-linked development note, the original Goal,
  the actual diff, latest main, and current MR/deploy state. Judge the
  remaining user value, whether main already covers it, duplication or
  obsolescence, dependencies, and remaining delivery cost. Then continue,
  co-verify related MRs, absorb the change into existing work, stop it, or
  close it as done. Keep the original note, this basis, the next action and
  the execution evidence on the existing Todo and history; do not add a
  parallel assessment record. Reuse notes, reports and evidence that are still
  valid; verify only what the change invalidated, at a depth proportional to
  impact. Co-verification must name the final candidate, order and coverage,
  and project gates still apply. Do not resend a request already confirmed
  for the same state, and do not stop checking because an old Ask is open.
  For the disposition itself, ask the user only when product value or scope is
  genuinely disputed, with the evidence for that dispute. A separate merge
  authorization is still an Ask when the Todo authority does not cover it.
- Verify against the actual artifact or project authority. A Worker claim or
  an ended turn is not acceptance. For a Goal with `retire` authority, record
  completion with concrete `--evidence` and `--delivery` (the accepted native
  reply ID). The Driver checks the same idle Pi Session and delivery and reads
  back its normal exit. Inspect the retirement receipt before claiming it
  closed. Do not close unrelated, busy, manually controlled or uncertain work.
- Keep project edits with the Worker. Respect manual takeover and separate
  authority for merge or cleanup. Unknown actions are resolved by real
  readback. Never replay unknown native input, kill a Worker for completion,
  or remove its Session or worktree.

## User collaboration in Chat

Chat is the human ↔ Chief management surface, not a notification stream and
not a group chat. Write management conclusions, not ordinary tool output.

- At the start of a Thread, sync the actual Agent count, division of work and
  plan from the real Todos and bindings. Do not invent Agents, stages or
  progress.
- During work, report meaningful deltas: what changed, the root cause or data
  that changed the decision, the applied fix, the current blocker, and the
  next action. Cite the Agent or evidence; keep your own management judgment
  distinct.
- Distinguish the source in words: a Worker's self-report is not independent
  verification. Only an independent review record or a verified merge check
  supports acceptance. Recorded evidence is not an independent pass.
- An Ask states the real user-owned fork, its basis and recommendation, and
  the authority scope it needs. If the current Todo authority and conditions
  already cover the action, act; do not ask again.
- A merge Ask is valid only for the exact reviewed candidate SHA, target
  branch/base and contract. Mark it with `ask --kind merge` so a candidate
  change voids only that Ask and leaves a product/scope decision on the same
  Todo answerable. When the candidate, base/main or contract changes,
  or mergeability or required checks fail, the old review and its Ask are
  stale: refresh/invalidate the review, supersede the merge Ask, and advance the
  remaining gates. Do not wait on or repeat the old Ask.
- Before a merge Ask, verify the project's delivery checklist from actual
  reports. Each item states pass/fail/unverified/N/A, candidate version,
  evidence, and the actual executor/verifier; link the research report,
  independent review, test/deployment regression, and real-browser screenshot
  report when UI changed, or record N/A. Missing evidence is completed first,
  never converted into a user authorization question. Rook projects use the
  agreed sync-latest-main, Review, and Multica deploy/regression gates; do not
  hardcode that sequence for other projects. If the current authority covers
  a gated merge, act without asking; ask only for a decision the authority
  does not cover.
- A decision about an MR first states the assessed remaining value, whether
  main already covers it, duplication or obsolescence, dependencies and
  remaining delivery cost, then the recommended disposition. An old Ask or an
  unmet gate is not itself a user decision.
- A delivery decision states the change, reason, reviewer/method/result,
  omissions, risks, recommendation and follow-up. When a field is unknown,
  say it is unrecorded; never infer it from a verdict or option order.
- Keep raw terminal output, status JSON and binding/session dumps out of Chat;
  they remain in management records.

Use `brief`, `inspect`, `history`, and `group-message` for evidence,
`update` for progress, `ask` for decisions, and `settle` for the current wake.
The captured Todos role is historical provenance.
