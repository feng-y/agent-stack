# Workflow

Definitions, versions and durable runs of workflows, on [SuperAgent](../superagent/README.md). Hoopoe is one host.
No Hoopoe or Rook dependency. A host creates a `WorkflowService` on its own `DocumentStore`; Hoopoe does so in
[`superagent-host/apps.ts`](../hoopoe/superagent-host/apps.ts).

| File | Owns |
| --- | --- |
| `src/definition.ts` | Op contracts and `check`, the only compiler. No imports, so the page runs the same code. |
| `src/engine.ts` | `advance(run, fact)`: the next state and what it asks for. Pure. |
| `src/service.ts` | Drafts, versions and runs in one store. A state and its effects, timers and child runs commit together. |
| `src/adapters.ts` | Runs the configured command of an op, or simulates it. |
| `src/types.ts` | What is stored and shown, as types a browser can use. |
| `web/` | The page, in React and TypeScript. The host passes in the API, storage, Runtimes and address; see [`ui/`](../ui/README.md). |
| `src/chat.ts` | One Chat message: the Workflow Bot proposes, the compiler checks. The host brings the Bots. |

## Following a Run in a Thread

The Workflow Bot can propose an existing published version and the inputs
provided in the conversation. The proposal uses the same confirmation form
and `startRun` contract as the Workflow library. Confirmation starts that
version. The conversation stores the request key before sending and shows
the resulting Run through `WorkflowThread`. A version change or a new draft
cannot change a pending request. If the response is lost, reopening the
confirmation reuses the key, so the same request cannot create a second Run.

The host authorizes access and supplies the root Run IDs to `WorkflowThread` in
`web/runs.tsx`. Use the host Thread identity as the React key so switching Threads
drops the old questions and controls. The component reads child Runs and rounds
from Workflow. It shows the active approval and keeps the full timeline collapsed.
Chat receives step status and numeric observations. Only an explicit decision on
the displayed Run, node and attempt can approve it.

A host can pass stable references in `startRun` as `correlation`. For a Rook
Channel and Task Thread these are `{ projectId, taskId }`. To link another Run
pass the same references plus `workflowRoot` set to the first Run ID. A retry uses
the same key and references. Reusing the key in another Task Thread fails even
after restart. These references do not grant access. The host checks membership
on reads and actions and owns the conversation history.

## What it follows

| Mechanism | Reference | Kept | Different, and why |
| --- | --- | --- | --- |
| Order | [Argo DAG](https://argo-workflows.readthedocs.io/en/latest/walk-through/dag/) | A failed step starts nothing new | One node at a time. Gates and explicitly optional approvals can branch. |
| Gate | [Argo Rollouts analysis](https://argo-rollouts.readthedocs.io/en/latest/features/analysis/) | pass goes on, fail stops, inconclusive is not a pass | Inconclusive ends the run at its stop node; a person may read the metric again. |
| Optional approval | [Power Automate approval outcome](https://learn.microsoft.com/en-us/power-automate/all-assigned-must-approve) | An explicit response selects the next step | Decline takes a declared skip path without creating an approval receipt. Without that path it stops the run. Skipping Y can reach Z’s own approval but cannot authorize Z. |
| Waiting | [Step Functions callback](https://docs.aws.amazon.com/step-functions/latest/dg/connect-to-resource.html) | Nothing is held while waiting | Facts arrive on SuperAgent's model-free control lane. |
| Outside calls | [Temporal Activity](https://docs.temporal.io/activity-definition) | One stable id per call | An unknown outcome is asked for first, never repeated blindly. |

## Rules that tests hold

- A run fixes its definition, every workflow it calls and every adapter at its start.
- An approval names exact values. A deployment of anything else does not compile, and is checked again right before the call.
- Types are names. An `ImageTag` or a `string` is not an `ImageDigest`, neither in a definition nor in what an adapter returns.
- An op's answer settles it only when it names the outcome. A crash, a timeout or noise is unknown: `status` is asked, and a call goes out again only after `absent`.
- `failed` in a status answer is final. A person can settle what the platform cannot tell, with evidence.
- Simulation uses the same engine and calls nothing.

## Adapters

`STATE_DIR/ops.json` is read at each use:

```json
{"ops": {"release.order@1": {"command": ["/abs/order-adapter"]},
         "my.notify@1": {"command": ["/abs/notify"], "title": "Notify", "in": {"text": "string"}, "out": {"receipt": "Receipt"}}}}
```

The command gets `execute` or `status` as its last argument and `{"operationId", "op", "args"}` on stdin. It prints one of
`{"status":"confirmed","outputs":{}}`, `{"status":"failed","error":""}`, `{"status":"running"}`, and for `status` also
`{"status":"absent"}`. It has 100 s to answer `execute`; a longer job answers `running`. One `operationId` takes effect once.
`git.checkout@1` works without an adapter.

## Not here yet

Loops (Rook's review and repair rounds), parallel branches, automatic compensation, retention of old runs, and several people
with different rights: the host names one actor. `hoopoe/src/chief_time/pipeline.py` still drives Hoopoe Tasks.

## Develop

    (cd superagent && npm ci && npm run build)
    (cd workflow && npm ci && npm test)

## Repeating a workflow

A node that calls a published workflow may set config `repeat` to the name of one of its `string` outputs. While a round ends with
that output `yes`, the same workflow runs again with the same inputs; anything else goes on to the next node. This is the standard
loop of a BPMN sub-process. It is for work whose number of steps is known only at run time, such as a release whose stops the platform
decides. Each round is a run of its own, so an approval of one round never covers the next, and a failed round stops the whole run.
After 20 rounds the run stops and waits for a person. A simulation shows one round.
