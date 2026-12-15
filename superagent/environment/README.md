# SuperAgent host environment

Host-side deployment component, separate from SuperAgent Core and Hoopoe's
business state. The native runtime remains responsible for tool permissions.
This component owns versioned local hooks, explicit installation, and read-only
health checks. It is not a sandbox or a second authorization service.

## First increment: rm-root guard

Incident: the existing local Claude Code Bash PreToolUse hook lost a literal
shell assignment and the successful cd context of an ordinary temporary-file
cleanup. The user wants normal bounded scratch/worktree cleanup without repeated
false positives, while retaining root protection and review of unknown targets.

Design:
- Keep the existing deny/ask contract; no affirmative permission override.
- Resolve only supported literal shell contexts. Unsupported or ambiguous
  expansions, control flow, and root targets retain ordinary review/protection.
- Never execute shell text to determine a target. Keep native runtime policy.
- Install explicitly to the selected native Claude configuration, preserve
  unrelated settings and hooks, back up replaced managed files, verify contents.
- Doctor is read-only: check the expected hook and registration, report drift.
  Hoopoe consumes this health result; it does not own a second copy of the rule.

Acceptance: reproduce the incident; check bounded temp and linked-worktree
cleanup, root refusal and ambiguous targets; exercise installation/doctor and
drift detection in a temporary config before adopting the existing live hook.
No destructive test commands are executed. Do not change existing production
Hoopoe profiles or automatically grant permissions.

## Install and check

Run from a reviewed checkout on the host that owns the native Runtime:

```sh
python3 -I superagent/environment/agent_environment.py install
superagent-environment doctor --runtime claude-code
```

For an existing unmanaged local guard, installation refuses replacement unless
the operator explicitly authorizes the exact previously reviewed SHA-256:
`install --adopt-sha256 <reviewed-old-hook-sha256>`. The old guard is backed up
by content digest. Existing matching hook registration is not rewritten.
The doctor checks the component manifest, installed executable and assets,
native guard bytes and the selected user-level configuration registration;
it is not proof of every project/managed settings override or a runtime sandbox.

The standard installation exposes `superagent-environment` in
`~/.local/bin`. Hoopoe's `chief-time doctor` consumes its versioned JSON
result under `checks.runtime_environment`. Missing/unhealthy components are
reported rather than silently installed or used to loosen native policy.
The first adapter is Claude Code on Mac/Linux; other runtimes require their
own native adapter and evidence.

## Delegated remediation

The controller may diagnose without modifying the environment. For remediation,
a user grant must identify the host/runtime and supported operation scope.
The effect executor rechecks the grant and expected artifact identity before
using the explicit installer; an unknown local hook cannot be adopted merely
because the model encountered a permission prompt. Record the before/after
health evidence and resume the affected worker through its existing journal.
Runtime permission decisions must identify the specific live request; no
blanket approval or terminal-key fallback. This component does not issue
authority or claim native request-scoped approval support.
