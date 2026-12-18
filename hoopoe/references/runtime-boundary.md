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
