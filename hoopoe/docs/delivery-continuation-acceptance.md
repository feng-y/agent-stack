# Delivery continuation acceptance
The user hands over a goal and an acceptance bar. Hoopoe owns implementation,
review, repair, and verification within that scope. The user should not have to
watch worker status or repeat an authorized instruction. Merge and release are
separate decisions.

## Observed baseline
A real task demonstrated several cycles of independent review rejecting a
candidate, automatic repair dispatch, and re-review. The final candidate passed
independent local tests and browser replay. Two integration checks were skipped.
This proves the local review and repair loop, not remote evaluation or delivery.

The local Todo was then marked completed while the registered pipeline still
showed Development active and formal Review pending. No remote merge request
target or typed formal review receipt existed. Three already-arrived worker
events were settled as terminal; all existing timers had fired, so no timer
cancellation was observed on this task. The native runner checks Todo readiness
before looking up a delivery target. Merely adding an MR target would not
make a prematurely completed Todo runnable.

## Required verification
1. Accept a local review for the exact candidate. If formal stages remain, keep
   the Todo actionable and persist the local receipt without treating it as a
   formal verdict. Restart: recover the same candidate and pending work without
   replaying completed effects. Pack UI/CLI state from the same persisted truth.
2. With express MR authority, create or recover one matching remote MR. In a
   controlled forge fixture, lose the creation response, restart, and reconcile
   the existing MR by owned project and branch. A known IID with pending GitLab
   diff refs is a read-only wait, not an absent MR or a reviewable head.
   Once refs arrive, require exact head/base and target before proceeding once.
   Wrong head or ambiguous ownership must not advance. Test no-authority denial.
3. Verify true completion and cancellation preserve their existing cleanup
   semantics. Verify another ordinary Todo is unaffected. Show which remote
   stages were actually exercised rather than equating mocks with delivery.
