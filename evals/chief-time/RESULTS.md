# Chief Time V1 — implementation evidence

## Scope and baseline

Implementation in an isolated worktree of `feng-y/skill`, based on `755226b`.
No live project Todo or existing worker was adopted. No Rook changes, global
Skill installation, production scheduler, or shared hc restart.

The independent invocation reason is the persistent cross-Todo management
responsibility. Existing Verify and Eval remain the owners of proof sufficiency
and agent-behavior measurement. Chief coordinates those capabilities rather than
introducing a second semantic owner.

## State-machine checks (TLC)

| Model | Scope | Result |
| --- | --- | --- |
| ChiefWake | Two event identities, one open wake, transport failure, late claim, bounded recovery, manual mode, one controller replacement, atomic disposition | 454 reachable states, 1,408 steps, 9 rules hold (including NoDeadlock) |
| ChiefAction | Two independent Todos, one stable effect intent each, generations 0/1 and revisions 0/1, unknown external outcome, authority revocation, acceptance proof | 59,576 reachable states; 9 rules hold (including NoDeadlock) |
| ChiefAction single | Same model, one Todo for readable projection | 476 reachable states, 1,628 steps; 9 rules hold |
| ChiefEnvironment | Environment repair executor: two Todos with one grant each, two concurrent executors, target lock, crash, revoke, version change, generation and revision change, lock-free status | 17,004,208 distinct states, depth 25; 5 invariants and 1 action property hold; 6 negative controls violate their rule |
| ChiefRecovery | Repair flow per Todo: drift, grant match, repair, Worker resume by send, receipt, completion or person decision | 20,088,324 distinct states, depth 35; 7 invariants hold; 5 negative controls violate their rule |
| ChiefArtifact | Repair bytes and writers: two Profiles on one target, PATH artifact replaced at any step, parent crash with a live installer child, timeout, lock-guarded status | 26,470 distinct states, depth 39; 5 invariants and 1 action property hold; 6 negative controls violate their rule |
| ChiefNotification | One feedback message, at most one replacement wake, late claim, durable settlement, visible block after two missed claims | 16 reachable states including the fenced switch to SuperAgent; the silent-exhaustion control violates `NoSilentExhaustion` |

`model/verify-environment.sh <logdir>` reproduces the ChiefEnvironment, ChiefRecovery, ChiefArtifact and ChiefNotification checks. It checks the TLC exit code and the named outcome, and `MODELS=<names>` selects models.

The checked Mermaid projections are `model/ChiefWake.mmd`,
`model/ChiefAction.single.mmd`, and `model/ChiefNotification.mmd`. The full
two-Todo model exceeds the upstream 500-state chart budget. The actual model inputs,
configurations, and view modules are in `model/`.

Reproduce with installed pstack statechart and TLC (using a new scratch output
directory for each run):
```bash
cd <skill-repo>
source "$HOME/.local/share/to-pages/statechart-env.sh"
p="$HOME/.local/share/to-pages/statechart/scripts/statechart"
d="$(mktemp -d)"
"$p" evals/chief-time/model/ChiefWake.tla --config evals/chief-time/model/ChiefWake.cfg --view evals/chief-time/model/ChiefWake.view.mjs --out "$d/wake"
"$p" evals/chief-time/model/ChiefAction.tla --config evals/chief-time/model/ChiefAction.cfg --view evals/chief-time/model/ChiefAction.view.mjs --out "$d/action"
"$p" evals/chief-time/model/ChiefAction.tla --config evals/chief-time/model/ChiefAction.single.cfg --view evals/chief-time/model/ChiefAction.view.mjs --out "$d/action-single"
"$p" evals/chief-time/model/ChiefNotification.tla --config evals/chief-time/model/ChiefNotification.cfg --view evals/chief-time/model/ChiefNotification.view.mjs --out "$d/notification"
```

The wake model abstracts nonterminal event batching, and the effect model
abstracts a stable intent, not arbitrary model-generated actions. It assumes
external absence/application and acceptance proof are actually established.
It does not prove CLI atomicity, multi-host availability, model judgment,
timer retirement, or liveness under permanently unavailable transport.
Normal terminal-state retirement and stale observations are exercised in code.

## Implementation checks

```bash
python3 -m unittest discover -s skills/chief-time/tests -v
```

Final focused suite: **20/20 passed**. Initial 18 passed, then the live probe
revealed a redundant timer/pending-event retirement gap; fixes added regression
coverage for closing a Todo and retiring events on wake release. The live
profile was upgraded from schema version 0 to 1 without losing its identity,
completed Todos or memory. The suite covers concurrent wake/claim, duplicate
and late delivery, transport recovery, same-intent retry only after absence,
manual takeover before/after invoke, stale controller/revision, worker identity,
independent Todos, timer dedupe, completion evidence, terminal retirement, and
memory/authority separation.

## Actual native Runtime and hc verification

All probes used a separate HC_SESSION and scratch XDG roots, not the user's hc
core. hc version 0.1.23; Linux Codex CLI 0.173.0 and Claude Code 2.1.334.

| Probe | Observed result |
| --- | --- |
| Claude Code explicit native Skill activation using the existing pro_cc profile | Passed. Actual native terminal bound, generation 1, automatic mode. |
| Real autonomous wake | Passed. Separate driver sent the wake to an idle/done native Chief. Durable wake claim occurred, not merely a send receipt. |
| Two managed synthetic Todos | Passed. Chief independently read a file containing the exact marker CHIEF_EVIDENCE_OK (18 bytes, SHA-256 eb5e2a0a3bb685a36041ffae0dab4786916e8571de4066d39b55b8577277fd50), recorded evidence and completed the artifact Todo. |
| Actual mediated hc send to a Codex Worker | Passed. One confirmed send, receipt started=true; actual worker assistant reply was exactly CHIEF_WORKER_PROBE_20261209. Chief read the real transcript and completed the second Todo. Wake settled, one outcome record, no unresolved action, no repeat send. |
| Reopen / upgrade persistent state | Passed. The same Chief identity, both completed Todos, and sourced Memory survived. Redundant terminal timers/events were retired. |
| Restart driver and actual timer deadline | Passed. A 2-second timer fired with observed lag 0.201 seconds in one sample, even in manual mode with no native work required. Stop returned exit code 0; worker remained live. Not a timing SLA. |
| Replace with a new actual Claude Code Session | Passed. Same logical Chief ID, generation 1 to 2, completed Todos and Memory preserved, new binding in manual mode. |
| Codex as Chief on Linux | Blocked by host environment: bwrap pivot_root Operation not permitted; native hook approval also unavailable under the selected no-approval policy. No state mutation from this attempted activation. Codex as Worker passed the bounded message probe. |
| Codex as Chief on Mac | Blocked before startup: installed CLI wrapper could not find its vendor executable (ENOENT). No Chief activation. |
| Ordinary Claude Code without configured provider | Blocked: not logged in. The existing pro_cc profile passed the actual native tests. |

Live synthetic scenario is an end-to-end capability smoke, not a representative
long-duration development management Eval. Actual mediated launch, RDR /
remote multi-host adoption, unclaimed transport fault injection with a real
native session, and sustained 3–5 real-project Todo management remain to verify.
The hc done-state send check is not atomic; the code never force-sends and
requires a durable claim, but the residual input race remains. This single-user
harness is cooperative; it is not an OS authorization sandbox.

The implementation is ready for a controlled Claude Code-first pilot, not a
claim of full product acceptance, Codex-Chief parity or reduced management cost.
No automatic merge/deploy is provided in this version.


## Product completeness and engineering replay (follow-up)

The previous two-marker run was a runtime smoke, not the product acceptance promised in the design. This increment adds project/spec references, editable priority and acyclic dependencies, dependency release and revocation, versioned user decisions and answer events, existing-worker discovery/adoption/release, explicit user launch profiles, native launch association by identity and labels, bounded brief/inspect/history views, decision and activity page sections, acknowledgement, and a fallback review for eligible unresolved goals. Logical action deduplication now survives ordinary progress revision changes. A stale unclaimed notification can be fenced before one automatic supersession of the same event batch; unknown external effects are never retried on that basis. Quiet settlement retains the journal without requiring a user-facing no-change message. Native association and readiness are distinct.

### State and code checks

- Baseline 20 tests plus 14 focused product regressions: 34/34 passing, including v1-to-v2 migration, dependency admission/revocation, priority, decision versioning, independent goals, stable action identity, native association, worker release, fallback review, stale wake fencing, context/page escaping, recovery events, quiet settlement, profile registration and acknowledgement.
- Existing ChiefWake/ChiefAction models are historical finite abstractions of the earlier runtime mechanisms. ChiefGate adds the readiness gates: 1,464 reachable states, 8 rules hold (including NoDeadlock). ChiefNotification checks one replacement wake and visible or quiet settlement. The model requires a visible block after both wakes have missed their claims. The v0.2.34 implementation follows the silent-exhaustion counterexample. A live check must show that the webpage exposes the block, retains the original feedback, and settles only after a durable claim. For a switch to SuperAgent, the new Run must consume the same feedback ID once and the old wake must be fenced. These models do not prove full implementation equivalence or provider liveness.

### Native five-goal replay

One isolated hc core, a real Claude Code Chief using the existing pro_cc configuration, two actual Git worktrees containing failing implementations and original acceptance tests, and five persisted Todos. The operator registered fixture-only scope, the launch profile, goal contracts and one existing Worker binding. Both self-created fixture repositories required native workspace trust confirmation; the operator provided the actual trust acknowledgements and a fixture-only retry policy choice. No routine Worker follow-up or direct implementation intervention occurred. The Chief identified an existing Worker's narrow completion, independently found failing tests, sent a repair, and accepted the real result. It created and automatically associated the second Worker, held its trust decision until the recorded response, and dispatched the implementation. The dependent independent review started after its prerequisite completed; it used a native read-only specialist. The policy goal resumed after the recorded user answer. The manual goal retained revision 1 and received no actions.

Outcome: 4/4 automatically managed goals completed; 1 manual goal remained untouched; 4 settled wakes; 3 confirmed mediated hc effects (one launch and two sends); zero unknown/prepared actions, zero active timers. Both initial public suites failed before the run and both passed afterward (3 tests per worktree). Independent post-run verification checked the unchanged acceptance files against the initial commit and passed 100 generated cases per project (200/200). Native Worker discovery returned the two actual bound Worker identities. The private page passed four DOM/layout checks (1440px and 402px, light/dark): no horizontal document overflow; required sections and evidence present. This is not a complete visual/interaction audit.

Reproducible fixture: `product_fixture.py setup <new-private-root>`, then `product_fixture.py verify <root>` (initially fails; after actual repairs passes). `product-replay-results.json` contains the sanitized actual result, code diffs and durable dispositions; it is not a synthetic expected result. The final two small recovery/quiet changes have focused code and model coverage; they were not exercised as another full native five-goal run.

### Remaining product gates

Real multi-project field use (3–5 actual user development goals), empirical management-cost reduction, repeated native behavioral runs under failure, multi-host/RDR operation, host-level service recovery, and Codex as Chief remain unproven. The earlier Linux Bubblewrap and Mac Codex missing executable blockers remain. Discovery is not automatic adoption of unrelated agents: user-authorized scope and binding are intentional. No live user project or existing production controller was altered. No new runtime, Web service or Northstar dependency. This is materially closer to the V1 product and suitable for controlled Claude Code-first field testing, not full product acceptance.


## Group Chat increment

See GROUP-REVIEW.md for the Podcode/Chatter/agentchattr/Alma review and group-replay-results.json for actual isolated Claude/Codex replies, human takeover, FIFO and idempotent replay. The full focused suite passed 41/41. This adds a local group client and private group page without changing Rook or hc. It does not yet deliver the complete graphical host/plugin experience or multi-host structured reply capture.


## Target product increment

See TARGET-PRODUCT.md for the consolidated product and architecture decisions.
Actual native replacement and continuation, logical membership, route fencing,
original transcript correlation, durable client message IDs, native Herdr mod
and shared local/remote reader are implemented. The real isolated replay moved
Worker t2 to t5 and Chief t1 to t7; the Chief processed a pending message and
remembered the persisted preference. Seven native records reparse with zero
additional inserts on the second pass, no unresolved actions. 50/50 focused
tests pass. ChiefRoute checks 41 reachable states, 115 steps, 9 rules.
The Mac app rendered the actual Linux fixture; remote native reader retrieved
the exact replacement reply. Test operator supplied new sessions and Driver
restart. Full host reboot, complete remote management loop, production pilot
and Codex Chief remain unverified. No Rook or live project modification.


## Portable release increment

See DEPLOYMENT-REVIEW.md and portable-release-results.json. Release 0.1.0-rc1
was installed independently in two Linux roots and on macOS. Actual isolated
Claude native migration preserved the original Worker and Chief identities,
Memory, previous reply and queued instruction; source activation was fenced,
a newly started Chief settled a real wake after reviewing both actual replies.
56 focused tests passed. Mac imported the synthetic archive stopped and
passed Herdr native mod check; no second controller was activated.

## Standard Python distribution (0.1.0rc2)

The custom RC1 tar installer is superseded by a setuptools Python package and
native skills CLI installation. Runtime code resides in
skills/chief-time/src/chief_time; the canonical Skill resources remain in
skills/chief-time and are included in the wheel. Herdr calls the console entry
point directly. There is no second runtime implementation inside the installed
Skill.

Evidence: pip-release-results.json. The wheel and sdist were built without
network dependencies; rebuilding from the sdist preserved all 20 runtime and
Skill resource files byte for byte. All 56 focused tests passed. Actual
wheel-installed Claude Code Chief completed a fixture Todo by reading persisted
Memory, dispatching one Worker, ingesting its real native reply, and settling
two wakes. No unresolved action remained. Native skills CLI installation
was verified in a clean HOME and installed on a Linux host. Mac installed the
same wheel, updated the Herdr Mod, passed native Mod check and remote console
entry/state access. Existing production Profile identity and schema remained
unchanged and stopped. PyPI publication, Codex-Chief parity, host reboot and
real-world multi-host management remain outside this acceptance.

## Bundled native Skill installer (0.1.0rc3)

The wheel now exposes an explicit `chief-time install-skill` command. It
installs only the canonical role resources into native Codex/Claude Code
discovery paths, maintains content hashes for safe updates, and adopts
existing matching Skill copies. It does not require Node.js, modify Runtime
configuration, activate Chief, or create a profile. Standard pip installation
itself has no hidden user-directory post-install side effect.

All 60 focused tests passed (four installer-specific regressions plus the
existing 56). The wheel was installed in a clean Python 3.10 venv, and
`install-skill` executed twice in a clean HOME with PATH limited to
/usr/bin:/bin. Both native paths resolved to the packaged role resources,
without creating a profile or copying the Runtime into the Skill. The actual
rc2 installation on that Linux host was upgraded via pip to rc3; the prior skills CLI
copy was adopted, version/hash manifest verified, and the original default
Profile remained stopped with the same identity. RC3 wheel and sdist were
built successfully. This packaging-only increment reuses the prior RC2
native execution replay; no new production workload was adopted.
