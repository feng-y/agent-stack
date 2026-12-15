--------------------------- MODULE RunHost ---------------------------
(*
  Run / Session lease contract from src/run.ts RunHost.

  At most one live active Run per scope. A call made while the active lease is live is
  rejected (run_busy) and is not modelled as a transition. An expired active Run is resumed
  with the same runId and session; otherwise a fresh Run starts with the event's session or a
  fresh one. Every admission/recovery creates a new claim generation. Release and extend only
  accept the current generation. A settled run's lease is zero; a stale generation cannot
  settle.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Events, Workers, Runs, Sessions, Lease, MaxClock, MaxGen

States == {"none", "running", "completed", "failed", "deferred"}
(* Bounded model: e1 requests sessA, e2 requests sessB; both scope names are in cfg. *)
EventSession == [s \in Scopes |-> [e \in Events |-> IF e = "e1" THEN "sessA" ELSE "sessB"]]
Dummy == [state |-> "none", claimGen |-> 0, claimWorker |-> "none", claimUntil |-> 0, sessionId |-> "none"]

VARIABLES sessions, runs, clock

vars == <<sessions, runs, clock>>

Init ==
  /\ sessions = [s \in Scopes |-> [activeRunId |-> "none", sessionId |-> "none",
       leaseUntil |-> 0, gen |-> 0]]
  /\ runs = [s \in Scopes |-> [r \in Runs |-> [state |-> "none", claimGen |-> 0,
       claimWorker |-> "none", claimUntil |-> 0, sessionId |-> "none"]]]
  /\ clock = 0

TypeSessions ==
  /\ sessions \in [Scopes -> [activeRunId : (Runs \cup {"none"}), sessionId : (Sessions \cup {"none"}),
       leaseUntil : 0..MaxClock + Lease, gen : 0..MaxGen]]
TypeRuns ==
  /\ runs \in [Scopes -> [Runs -> [state : States, claimGen : 0..MaxGen,
       claimWorker : (Workers \cup {"none"}), claimUntil : 0..MaxClock + Lease,
       sessionId : (Sessions \cup {"none"})]]]
TypeOK == /\ TypeSessions /\ TypeRuns /\ clock \in 0..MaxClock

Admit(w, s, e, r) ==
  LET cur == sessions[s]
      live == cur.activeRunId /= "none" /\ cur.leaseUntil > clock
      resumed == cur.activeRunId /= "none"
      runId == IF resumed THEN cur.activeRunId ELSE r
      prior == runs[s][runId]
      sid == IF resumed THEN cur.sessionId ELSE EventSession[s][e]
      gen == prior.claimGen + 1
  IN /\ ~live
     /\ resumed \/ prior.state /= "running"
     /\ prior.claimGen < MaxGen
     /\ runs' = [runs EXCEPT ![s][runId] = [state |-> "running", claimGen |-> gen,
          claimWorker |-> w, claimUntil |-> clock + Lease, sessionId |-> sid]]
     /\ sessions' = [sessions EXCEPT ![s] = [activeRunId |-> runId, sessionId |-> sid,
          leaseUntil |-> clock + Lease, gen |-> gen]]
     /\ UNCHANGED clock

Release(w, s, state) ==
  LET cur == sessions[s]
      runId == cur.activeRunId
      run == IF runId = "none" THEN Dummy ELSE runs[s][runId]
  IN /\ state \in {"completed", "failed", "deferred"}
     /\ runId /= "none"
     /\ run.state = "running"
     /\ run.claimWorker = w
     /\ run.claimGen = cur.gen
     /\ run.claimUntil > clock
     /\ cur.leaseUntil > clock
     /\ runs' = [runs EXCEPT ![s][runId] =
          [run EXCEPT !.state = state, !.claimUntil = 0]]
     /\ sessions' = [sessions EXCEPT ![s] =
          [cur EXCEPT !.activeRunId = "none", !.leaseUntil = 0]]
     /\ UNCHANGED clock

Extend(w, s) ==
  LET cur == sessions[s]
      runId == cur.activeRunId
      run == IF runId = "none" THEN Dummy ELSE runs[s][runId]
  IN /\ runId /= "none"
     /\ run.state = "running"
     /\ run.claimWorker = w
     /\ run.claimGen = cur.gen
     /\ run.claimUntil > clock
     /\ runs' = [runs EXCEPT ![s][runId] = [run EXCEPT !.claimUntil = clock + Lease]]
     /\ sessions' = [sessions EXCEPT ![s] = [cur EXCEPT !.leaseUntil = clock + Lease]]
     /\ UNCHANGED clock

Recover(w, s) ==
  LET cur == sessions[s]
      runId == cur.activeRunId
      run == IF runId = "none" THEN Dummy ELSE runs[s][runId]
      gen == cur.gen + 1
  IN /\ runId /= "none"
     /\ cur.leaseUntil <= clock
     /\ cur.gen < MaxGen
     /\ run.state = "running"
     /\ runs' = [runs EXCEPT ![s][runId] = [run EXCEPT !.claimGen = gen,
          !.claimWorker = w, !.claimUntil = clock + Lease]]
     /\ sessions' = [sessions EXCEPT ![s] = [cur EXCEPT !.gen = gen,
          !.leaseUntil = clock + Lease]]
     /\ UNCHANGED clock

Tick ==
  /\ clock < MaxClock
  /\ clock' = clock + 1
  /\ UNCHANGED <<sessions, runs>>

Idle == UNCHANGED vars

Next ==
  \/ \E w \in Workers, s \in Scopes, e \in Events, r \in Runs: Admit(w, s, e, r)
  \/ \E w \in Workers, s \in Scopes, st \in {"completed", "failed", "deferred"}: Release(w, s, st)
  \/ \E w \in Workers, s \in Scopes: Extend(w, s)
  \/ \E w \in Workers, s \in Scopes: Recover(w, s)
  \/ Tick
  \/ Idle

Spec == Init /\ [][Next]_vars

(* At most one Run is running in a scope (it is the one the session points at). *)
OneActiveRun ==
  \A s \in Scopes:
    Cardinality({r \in Runs: runs[s][r].state = "running"}) <= 1

ActiveMatchesSession ==
  \A s \in Scopes:
    sessions[s].activeRunId /= "none" =>
      LET id == sessions[s].activeRunId
      IN /\ runs[s][id].state = "running"
         /\ runs[s][id].claimGen = sessions[s].gen
         /\ runs[s][id].claimUntil = sessions[s].leaseUntil

(* A settled Run carries no lease, and every generated claim is current. *)
SettledNoLease ==
  \A s \in Scopes, r \in Runs:
    runs[s][r].state \in {"completed", "failed", "deferred"} =>
      runs[s][r].claimUntil = 0

(* Resume keeps the prior session; a fresh Run uses the event's requested session. *)
SessionBound ==
  \A s \in Scopes:
    sessions[s].activeRunId /= "none" =>
      sessions[s].sessionId = runs[s][sessions[s].activeRunId].sessionId

(* The lease only grows while the same generation holds it; it never crosses generations. *)
LeaseGeneration ==
  \A s \in Scopes:
    sessions[s].activeRunId /= "none" =>
      sessions[s].gen = runs[s][sessions[s].activeRunId].claimGen

NoForeignRun ==
  \A s \in Scopes, r \in Runs:
    runs[s][r].state /= "none" => runs[s][r].claimGen > 0

CheckClock == clock <= MaxClock

SessionActiveRun == \A s \in Scopes: sessions[s].activeRunId \in Runs \cup {"none"}
SessionIdValue == \A s \in Scopes: sessions[s].sessionId \in Sessions \cup {"none"}
SessionLeaseValue == \A s \in Scopes: sessions[s].leaseUntil \in 0..MaxClock + Lease
SessionGenBound == \A s \in Scopes: sessions[s].gen \in 0..MaxGen

=============================================================================
