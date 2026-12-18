# Hoopoe runtime and delivery boundary

1. Invoke the selected native or user-registered runtime with its original
   launch configuration. Do not add a sandbox, permission mode, tool/MCP
   restriction, or a requirement to reauthorize routine Pipeline work.
2. Start, recover and observe worktrees, development, Review and Multica within
   the authority of the active Pipeline. Worktree and concurrency belong to the
   Pipeline. Neither comes from the Bot's definition. When an admitted launch
   can prepare native folder trust, scope it to its own managed checkout.
3. Read exact native prompts and receipts; keep the same dispatch while
   recovering. Do not create a second workspace approval policy, grant trust
   to unrelated directories, or convert unknown delivery into a repeat send.
4. Merge and production release require the user's explicit authorization.
   Evidence of a successful earlier stage is not permission for either.

CI exercises this contract with the startup trust, launch, native approval and
Pipeline tests in `hoopoe/tests`. Test the ordinary owner-configured runtime,
not a policy fixture alone, before claiming the delivery loop is usable.

### Native Chief takeover

When a Chief is stuck, the local operator can fence that exact generation with
`hoopoe-cli --goal <goal> takeover --generation <observed> --reason "<evidence>"`.
This does not kill the old terminal, launch a replacement, change any Todo's
authority, or confer permission to merge or publish. The existing Task,
worktree, Worker identities and pending input stay in the owning Core.

The old wake is abandoned, its unhandled messages become available to a new
Chief, and late admissions from the old generation fail. An in-flight action
keeps its original receipt and must be reconciled before replacement starts.
A confirmed older launch that is still waiting for a Worker identity must be
associated before a new Worker is dispatched for that Todo.

Use normal `start` with a distinct terminal or the configured runtime after
reconciliation. The retired terminal will not be selected by its old labels.
The destination must demonstrate that it received its own task input; a shared
worktree, recent transcript, or successful process start is not that evidence.

For newly launched development Bots, the task panel shows the recorded
dispatch separately from the stage. A confirmed spawn is not a binding, a
binding is not receipt of the instruction, and a candidate report is not
validation. The Worker can acknowledge the exact send with
`post @chief ... --kind progress --reply-to <chief-msg-id>`; a validated
exact native transcript can also establish that receipt after restart.
Report a tested candidate with
`post @chief ... --kind complete --reply-to <chief-msg-id> --candidate <full-sha>`.
The Core checks the latest dispatch's report against the actual clean
worktree, pinned test evidence and open MR before entering Review. Manual
takeover may instead record independently verified operator evidence.
A late report remains tied to the original dispatch and cannot satisfy the
replacement's gate. No gate advances merge or release authority.

### Direct native Runtime host (opt-in)

Herdr is not needed for this execution lane. The Workspace operator starts
`hoopoe-core native-host <runtime.db> <programs.json> <private-socket>` with
the host account's own Claude Code and Codex executable paths. The program
configuration must be owner-only; the socket must live in an owner-only
directory. The host does not rewrite either program's login, project-trust,
or permission profile. Codex uses its App Server; Claude uses its native
stream-json control and event protocol.

A local operator selects an owned worktree with
`hoopoe-cli --goal <goal> native-execution <todo> register <json-file>`
using `{"runtime":"codex","worktree":"<exact owned worktree>"}`.
Set `HOOPOE_NATIVE_RUNTIME_SOCKET` or pass `--socket`. The same command
accepts `state`, `submit` (epoch, turn, text), `select` (epoch, runtime,
optional model), `answer` (exact request), `interrupt`, and `reconcile`.
An admitted unresolved send must be read back, not submitted again.
Switching models affects a new turn. Switching runtimes keeps the Todo and
worktree, retires the old connection, and carries a bounded excerpt to the
new runtime without reusing the old native session ID.

Direct binding refuses an existing or uncertain terminal launch. After binding,
the same Todo cannot start another Worker through Herdr. Canonical execution
observations can be imported by `state` or the Core tick. A received native
turn can mark Development active; it never substitutes for a candidate receipt,
independent Review, merge or release. This operator lane does not, by itself,
start an unattended controller or install a production service.

The Workbench uses the same owner-side socket after CLI registration.
The task keeps one conversation while its selected model or Runtime changes;
a settled receipt and input from the retired epoch cannot affect a new turn.
If a control response is lost, reopen state and read back the operation before
sending again. Direct Runtime is opt-in, not yet the default pipeline driver.

### Durable follow-ups

The Workbench queues additional instructions while the owning native turn is working. Each message has a stable ID and a revision for edit/remove. The queue belongs to the owning Task and follows that Task's selected Runtime after a successful turn. A failed or interrupted turn holds subsequent messages until the operator explicitly resumes; an unconfirmed turn must be reconciled first. Restarting the host cannot replay an admitted message. When authorization or worktree ownership has changed, automatic dispatch stays blocked.

The existing `native-execution <todo> <operation> <json-file>` CLI also accepts:
- `enqueue`: `{"turn":"stable-id","epoch":1,"text":"next instruction"}`
- `queue_edit`: `{"turn":"stable-id","revision":1,"text":"edited instruction"}`
- `queue_cancel` or `queue_resume`: `{"turn":"stable-id","revision":1}`

Use `state` to read the current pending queue, revision and blocking reason after an uncertain result.

### Continue a Rook Pipeline at Review

An operator may pass `adopt_development` in the existing `native-pipeline` plan:
use the exact typed Development receipt reference shown by Hoopoe, alongside the
original owned worktree, runtime picks and local verification commands.
This does not adopt an arbitrary branch or an agent's textual success report.
The worktree must be clean and point at the sealed candidate, the open main MR
must have the same candidate and diff base, and no unresolved worker or competing
review may own the candidate. Hoopoe dispatches only the independent Review in
a separate checkout/session. It reruns the configured checks, retains the original
Development receipt, and will not start Multica evaluation, merge or publish.
Without `adopt_development`, a native Review still requires the preceding native
Development receipt in the same plan.

### Development → Review → Repair → Review

To authorize automatic repair iterations in a new native plan, include
`"repair_rounds": 1` (or the number authorized for that plan). Exact negative
Review outcomes stay in the journal. The Core launches one repair attempt from
the rejected SHA, under the same Todo and owned worktree, and verifies a clean
new descendant commit. A fresh Review uses its own checkout and native session.
Earlier native results cannot approve the new candidate. Unknown, malformed and
mismatched results are not treated as a negative approval to start repair.
Legacy plans without `repair_rounds` keep their existing behavior.

A typed Rook plan with a repaired commit stays waiting if the registered MR
still points at the rejected candidate. This is not permission to update the
MR. Only the correct open MR head and diff base allow a new Review. Successful
Review ends this inner loop; the runner does not itself start Multica, merge or
publish. Each round retains its distinct dispatch, receipts and evidence.
