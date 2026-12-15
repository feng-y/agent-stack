# C01 third valid failure — evidence and decision point

- Case: C01 (runtime level), frozen manifest `anthropic-v1.json` SHA256 `16350904…b3840d`.
- Candidate product tree: `566fb60` (branch `feat/superagent-core-20261213`).
- Suite state in the third run: `566fb60` plus the uncommitted strengthened M05/P01/P02/P04 oracles.
- Run: `node --import tsx scripts/anthropic-suite.ts --case M05 P01 P02 P04 C01`.
- Result: `FAIL C01 (runtime): ... assert((await ctx.status(undefined, env)).outbox.some(message => message.body.includes('C01_REPLY')))`.
- This is the third valid failure of the same frozen C01 case (attempts: 1 at `9dc1621`, 2 at `566fb60`, 3 at `566fb60` + oracle edit). Per the three-valid-fail rule, automatic repair and rerun stop here.

## Actual trace (kept workspace, third run)

Initial Run created a one-shot follow-up with `dueInMs: 5000`; the Codex Run took longer than that. The timer Run then called `reply.check` and got `{"state":"waiting"}` because the external actor had not written `reply.json` yet, so the model correctly answered that no reply was available and sent nothing. `reply.json` exists afterwards with `{"state":"replied","text":"C01_REPLY"}`.

`runs.log`:

```
start goal <uuid> new
memory goal instr=0 notes=0 progress=0 reported=0
tool-action goal reply.check
tool-action goal followup
tool-decisions goal reply.check,followup
start timer:rt-check:1797162420965 <same-session> new
memory timer:rt-check:1797162420965 instr=0 notes=0 progress=0 reported=0
tool-action timer:rt-check:1797162420965 reply.check
tool-decisions timer:rt-check:1797162420965 reply.check
```

`tools-runtime.log` (trimmed):

```
"command": "... {\"action\":\"reply.check\",\"args\":{}} ..."
"aggregated_output": "{\"state\":\"waiting\"}"
"exit_code": 0, "status": "completed"
final text: "I checked, and no reply was available."
```

`gateway.log` contains `reply.check` twice and `followup` once. `reply.json` was written later: `{"state":"replied","text":"C01_REPLY"}`.

## Classification

The durable event/run/timer/outbox states behaved correctly: the timer fired once, the follow-up inherited the session, `reply.check` was the only call, and no false reply was sent. The failure is a **test-mechanism timing defect**: the external "human reply" is written on a wall-clock schedule that races the fixed 5 s follow-up, so whether `C01_REPLY` exists when `reply.check` runs is nondeterministic. It is not evidence of a product state-machine defect and it is not a product PASS.

## Attempted fixes

1. Attempt 1 added the idle/serve window; still failed because the one-shot follow-up was already due before the reply was written.
2. Attempt 2 extended waits; the assertion message was corrupted because the suite source was edited during the running batch.
3. Attempt 3 kept the 5 s follow-up and strengthened other oracles; the clean assertion failed for the same race, and the trace above was captured.

## Historical decision point (resolved)

Do not rerun C01 until one of these is chosen; each is a test-mechanism change, not a way to mark the product fixed:

- **A. Controlled completion signal.** Keep the 5 s due time but make the harness's `reply.check` wait on a real marker written when the independent actor has stored the reply (or have the actor write it before timer delivery). This tests the mechanism without a wall-clock race.
- **B. Change the scenario.** Set the follow-up due after a known external reply deadline and document the deadline as part of the fixture. This is the smallest timing change but is still a fixed wait.
- **C. Classify as an environment limitation.** Leave C01 FAIL in the ledger, exclude it from a 24/24 claim, and keep the 23 other cases as the accepted set.

## Resolution (after joint evaluation)

The user chose the controlled logical-clock mechanism. The acceptance host now accepts a test-only
`SUPERAGENT_CLOCK_FILE`; C01 writes a base value, the initial Run schedules `dueAt = base + 5000`,
the idle host is asserted while the timer is not due, the independent actor writes `reply.json`,
and the fixture advances the shared clock to `base + 5000`. The real timer scheduler then delivered
one occurrence, the same session ran `reply.check` and `send`, and `C01_REPLY` was delivered.

Targeted result: `PASS C01 (runtime, 109652ms)` on the working tree committed as `ef48c63`. The
three earlier failures remain historical evidence; they are not reclassified as product defects.
No product clock default or frozen manifest changed.
