--------------------------- MODULE Effect ---------------------------
EXTENDS Naturals

CONSTANTS Scopes, Workers, Lease, MaxAttempts, MaxClock, StatusScopes, IdempotentScopes, Bug

HasStatus == [s \in Scopes |-> s \in StatusScopes]
Idempotent == [s \in Scopes |-> s \in IdempotentScopes]

States == {"none", "pending", "claimed", "confirmed", "failed", "unknown", "denied"}
Terminal == {"confirmed", "failed", "denied"}

VARIABLES eff, run, grant, delivered, inflight, clock, unauth, paused, pauseSpent

vars == <<eff, run, grant, delivered, inflight, clock, unauth, paused, pauseSpent>>

None == [state |-> "none", attempts |-> 0, worker |-> "none", until |-> 0,
         checked |-> FALSE, executed |-> FALSE, uncertain |-> FALSE]

Init ==
  /\ eff = [s \in Scopes |-> None]
  /\ run = [s \in Scopes |-> "idle"]
  /\ grant = [s \in Scopes |-> TRUE]
  /\ delivered = [s \in Scopes |-> 0]
  /\ inflight = [s \in Scopes |-> 0]
  /\ clock = 0
  /\ unauth = FALSE
  /\ paused = FALSE
  /\ pauseSpent = FALSE

TypeOK ==
  /\ eff \in [Scopes -> [state : States, attempts : 0..MaxAttempts + 1,
       worker : Workers \cup {"none"}, until : 0..MaxClock + Lease,
       checked : BOOLEAN, executed : BOOLEAN, uncertain : BOOLEAN]]
  /\ run \in [Scopes -> {"idle", "running", "decided", "done"}]
  /\ grant \in [Scopes -> BOOLEAN]
  /\ delivered \in [Scopes -> 0..3]
  /\ inflight \in [Scopes -> 0..3]
  /\ clock \in 0..MaxClock
  /\ unauth \in BOOLEAN
  /\ paused \in BOOLEAN
  /\ pauseSpent \in BOOLEAN

Live(w, s) == eff[s].state = "claimed" /\ eff[s].worker = w /\ eff[s].until > clock

Settle(s, st, u) == [eff[s] EXCEPT !.state = st, !.worker = "none", !.until = 0,
                     !.checked = FALSE, !.executed = FALSE, !.uncertain = u]

GiveUp(s) == IF eff[s].uncertain THEN "unknown" ELSE "failed"
Retry(s) == IF eff[s].attempts < MaxAttempts THEN "pending" ELSE GiveUp(s)

Apply(s) == IF Idempotent[s] /\ delivered[s] >= 1 THEN delivered[s]
            ELSE IF delivered[s] < 3 THEN delivered[s] + 1 ELSE 3

StartRun(s) ==
  /\ run[s] = "idle"
  /\ run' = [run EXCEPT ![s] = "running"]
  /\ UNCHANGED <<eff, grant, delivered, inflight, clock, unauth>>

Decide(s) ==
  /\ run[s] = "running"
  /\ run' = [run EXCEPT ![s] = "decided"]
  /\ IF Bug = "effect_in_run"
       THEN /\ inflight' = [inflight EXCEPT ![s] = IF @ < 3 THEN @ + 1 ELSE 3]
       ELSE UNCHANGED inflight
  /\ UNCHANGED <<eff, grant, delivered, clock, unauth>>

Commit(s) ==
  /\ run[s] = "decided"
  /\ run' = [run EXCEPT ![s] = "done"]
  /\ eff' = IF eff[s].state = "none" THEN [eff EXCEPT ![s].state = "pending"] ELSE eff
  /\ UNCHANGED <<grant, delivered, inflight, clock, unauth>>

CrashRun(s) ==
  /\ run[s] \in {"running", "decided"}
  /\ run' = [run EXCEPT ![s] = "running"]
  /\ UNCHANGED <<eff, grant, delivered, inflight, clock, unauth>>

Claim(w, s) ==
  /\ \/ eff[s].state = "pending"
     \/ Bug = "expired_reclaim" /\ eff[s].state = "claimed" /\ eff[s].until <= clock
  /\ eff[s].attempts < MaxAttempts
  /\ eff' = [eff EXCEPT ![s] = [@ EXCEPT !.state = "claimed", !.attempts = eff[s].attempts + 1,
             !.worker = w, !.until = clock + Lease, !.checked = FALSE, !.executed = FALSE]]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

\* Admission: the live grant and a running (not paused) host are read right before the call.
Recheck(w, s) ==
  /\ Live(w, s)
  /\ ~eff[s].checked
  /\ grant[s]
  /\ ~paused
  /\ eff' = [eff EXCEPT ![s].checked = TRUE]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

Deny(w, s) ==
  /\ Live(w, s)
  /\ ~paused
  /\ ~eff[s].checked
  /\ ~eff[s].executed
  /\ ~grant[s]
  /\ eff' = [eff EXCEPT ![s] = Settle(s, IF eff[s].uncertain THEN "unknown" ELSE "denied", eff[s].uncertain)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

Execute(w, s) ==
  /\ Live(w, s)
  /\ eff[s].checked \/ Bug = "no_recheck"
  /\ ~eff[s].executed
  /\ eff' = [eff EXCEPT ![s].executed = TRUE]
  /\ inflight' = [inflight EXCEPT ![s] = IF @ < 3 THEN @ + 1 ELSE 3]
  /\ unauth' = (unauth \/ ~eff[s].checked)
  /\ UNCHANGED <<run, grant, delivered, clock>>

Deliver(s) ==
  /\ inflight[s] > 0
  /\ inflight' = [inflight EXCEPT ![s] = @ - 1]
  /\ delivered' = [delivered EXCEPT ![s] = Apply(s)]
  /\ UNCHANGED <<eff, run, grant, clock, unauth>>

Confirm(w, s) ==
  /\ Live(w, s)
  /\ eff[s].executed
  /\ delivered[s] >= 1
  /\ eff' = [eff EXCEPT ![s] = Settle(s, "confirmed", FALSE)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

Fail(w, s, retryable) ==
  /\ Live(w, s)
  /\ eff[s].checked
  /\ ~eff[s].executed
  /\ eff' = [eff EXCEPT ![s] = Settle(s, IF retryable THEN Retry(s) ELSE GiveUp(s), eff[s].uncertain)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

UnknownOwnClaim(w, s) ==
  /\ eff[s].state = "claimed"
  /\ eff[s].worker = w
  /\ eff[s].executed
  /\ eff' = [eff EXCEPT ![s] = Settle(s, "unknown", TRUE)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

Expire(s) ==
  /\ Bug /= "expired_reclaim"
  /\ eff[s].state = "claimed"
  /\ eff[s].until <= clock
  /\ eff' = [eff EXCEPT ![s] = Settle(s, "unknown", TRUE)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

ReconcileConfirmed(s) ==
  /\ eff[s].state = "unknown"
  /\ HasStatus[s]
  /\ delivered[s] >= 1
  /\ eff' = [eff EXCEPT ![s] = Settle(s, "confirmed", FALSE)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

ReconcileAbsent(s) ==
  /\ eff[s].state = "unknown"
  /\ HasStatus[s]
  /\ delivered[s] = 0
  /\ inflight[s] = 0 \/ Bug = "absent_inflight"
  /\ eff' = [eff EXCEPT ![s] = Settle(s,
       IF eff[s].attempts < MaxAttempts THEN "pending" ELSE "failed", FALSE)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

RequeueIdempotent(s) ==
  /\ eff[s].state = "unknown"
  /\ ~HasStatus[s]
  /\ Idempotent[s] \/ Bug = "blind_requeue"
  /\ eff[s].attempts < MaxAttempts
  /\ eff' = [eff EXCEPT ![s] = Settle(s, "pending", TRUE)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

PersonResolve(s) ==
  /\ eff[s].state = "unknown"
  /\ ~HasStatus[s]
  /\ delivered[s] >= 1 \/ inflight[s] = 0
  /\ eff' = [eff EXCEPT ![s] = Settle(s, IF delivered[s] >= 1 THEN "confirmed" ELSE "failed", FALSE)]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth>>

Revoke(s) ==
  /\ grant[s]
  /\ grant' = [grant EXCEPT ![s] = FALSE]
  /\ UNCHANGED <<eff, run, delivered, inflight, clock, unauth>>

Tick ==
  /\ clock < MaxClock
  /\ clock' = clock + 1
  /\ UNCHANGED <<eff, run, grant, delivered, inflight, unauth>>

Pause ==
  /\ ~paused
  /\ paused' = TRUE
  /\ UNCHANGED <<eff, run, grant, delivered, inflight, clock, unauth, pauseSpent>>

Resume ==
  /\ paused
  /\ paused' = FALSE
  /\ UNCHANGED <<eff, run, grant, delivered, inflight, clock, unauth, pauseSpent>>

\* A paused host refuses admission before any call, at authorize or right before the call.
\* The attempt goes back; only Bug "pause_spends" counts it as a retryable failure.
Defer(w, s) ==
  /\ Live(w, s)
  /\ ~eff[s].executed
  /\ paused
  /\ eff' = [eff EXCEPT ![s] = IF Bug = "pause_spends" THEN Settle(s, Retry(s), eff[s].uncertain)
                                ELSE [Settle(s, "pending", eff[s].uncertain) EXCEPT !.attempts = eff[s].attempts - 1]]
  /\ UNCHANGED <<run, grant, delivered, inflight, clock, unauth, paused>>

Core ==
  \/ \E s \in Scopes:
       \/ StartRun(s) \/ Decide(s) \/ Commit(s) \/ CrashRun(s) \/ Deliver(s) \/ Expire(s)
       \/ ReconcileConfirmed(s) \/ ReconcileAbsent(s) \/ RequeueIdempotent(s) \/ PersonResolve(s)
       \/ Revoke(s)
  \/ \E w \in Workers, s \in Scopes:
       \/ Claim(w, s) \/ Recheck(w, s) \/ Execute(w, s) \/ Confirm(w, s)
       \/ UnknownOwnClaim(w, s) \/ Fail(w, s, TRUE) \/ Fail(w, s, FALSE)
  \/ Tick

Next ==
  \/ Core /\ UNCHANGED <<paused, pauseSpent>>
  \/ Pause \/ Resume
  \/ \E w \in Workers, s \in Scopes:
       /\ Deny(w, s) \/ Defer(w, s)
       /\ UNCHANGED paused
       /\ pauseSpent' = (pauseSpent \/ (paused /\ (eff'[s].state /= "pending" \/ eff'[s].attempts + 1 /= eff[s].attempts)))

Spec == Init /\ [][Next]_vars

OneEffect == \A s \in Scopes: delivered[s] <= 1

ConfirmedHasEffect == \A s \in Scopes: eff[s].state = "confirmed" => delivered[s] >= 1

FailedNoEffect == \A s \in Scopes: eff[s].state = "failed" => delivered[s] = 0 /\ inflight[s] = 0

DeniedNoEffect == \A s \in Scopes: eff[s].state = "denied" => delivered[s] = 0 /\ inflight[s] = 0

ExecuteAfterRecheck == ~unauth

PauseKeepsAttempt == ~pauseSpent

IntentWithAck == \A s \in Scopes: (run[s] = "done") <=> (eff[s].state /= "none")

NoDirectEffect == \A s \in Scopes: delivered[s] + inflight[s] > 0 => eff[s].state /= "none"

SettledNoLease == \A s \in Scopes: eff[s].state \in Terminal \cup {"unknown", "pending"} =>
  eff[s].until = 0 /\ eff[s].worker = "none"

ClaimShape == \A s \in Scopes: eff[s].state = "claimed" => eff[s].worker /= "none" /\ eff[s].until > 0

AttemptsBound == \A s \in Scopes: eff[s].attempts <= MaxAttempts

=============================================================================
