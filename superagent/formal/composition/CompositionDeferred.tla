--------------------------- MODULE CompositionDeferred ---------------------------
(*
  Cross-component composition for X02 and the approval part of X03.

  A Run parks a controlled operation (fixed digest) as a Deferred wait. The answer commits
  with its wake event in one transition. The resume Run rechecks permission and consumes the
  wait before the runtime; the external effect is guarded by the operation receipt so a crash
  after the effect and a replay do not repeat it. A permission denial invalidates the wait;
  the resume event then fails without an effect. A crash loses claims but not the wait, the
  receipt, or the deferred event.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Workers, Lease, MaxClock, MaxGen

Events == {"e1", "ans"}
WaitStates == {"absent", "open", "approved", "denied", "consumed", "invalidated"}

VARIABLES clock, ev, run, wait, applied, effects

vars == <<clock, ev, run, wait, applied, effects>>

AbsentEvent == [state |-> "absent", gen |-> 0, worker |-> "none", until |-> 0, session |-> "none"]
IdleRun == [state |-> "idle", gen |-> 0, worker |-> "none", until |-> 0, session |-> "none", evGen |-> 0]
AbsentWait == [state |-> "absent", digest |-> "none", session |-> "none"]

Init ==
  /\ clock = 0
  /\ ev = [s \in Scopes |-> [e \in Events |-> AbsentEvent]]
  /\ run = [s \in Scopes |-> IdleRun]
  /\ wait = [s \in Scopes |-> AbsentWait]
  /\ applied = [s \in Scopes |-> FALSE]
  /\ effects = [s \in Scopes |-> 0]

TypeOK ==
  /\ clock \in 0..MaxClock
  /\ ev \in [Scopes -> [Events -> [state : {"absent", "pending", "claimed", "done", "deferred", "failed"},
       gen : 0..MaxGen, worker : (Workers \cup {"none"}), until : 0..MaxClock + Lease,
       session : {"none", "A"}]]]
  /\ run \in [Scopes -> [state : {"idle", "running"}, gen : 0..MaxGen,
       worker : (Workers \cup {"none"}), until : 0..MaxClock + Lease,
       session : {"none", "A"}, evGen : 0..MaxGen]]
  /\ wait \in [Scopes -> [state : WaitStates, digest : {"none", "d1"}, session : {"none", "A"}]]
  /\ applied \in [Scopes -> BOOLEAN]
  /\ effects \in [Scopes -> 0..1]

Submit(s) ==
  /\ ev[s]["e1"].state = "absent"
  /\ ev' = [ev EXCEPT ![s]["e1"] =
       [AbsentEvent EXCEPT !.state = "pending", !.session = "A"]]
  /\ UNCHANGED <<clock, run, wait, applied, effects>>

Claim(w, s, e) ==
  /\ ev[s][e].state = "pending" \/ (ev[s][e].state = "claimed" /\ ev[s][e].until <= clock)
  /\ ev[s][e].gen < MaxGen
  /\ ev' = [ev EXCEPT ![s][e] = [ev[s][e] EXCEPT
       !.state = "claimed", !.gen = ev[s][e].gen + 1,
       !.worker = w, !.until = clock + Lease]]
  /\ UNCHANGED <<clock, run, wait, applied, effects>>

StartRun(w, s, e) ==
  /\ ev[s][e].state = "claimed"
  /\ ev[s][e].worker = w
  /\ ev[s][e].until > clock
  /\ run[s].state = "idle"
  /\ run[s].gen < MaxGen
  /\ run' = [run EXCEPT ![s] =
       [state |-> "running", gen |-> run[s].gen + 1, worker |-> w,
        until |-> clock + Lease, session |-> ev[s][e].session, evGen |-> ev[s][e].gen]]
  /\ UNCHANGED <<clock, ev, wait, applied, effects>>

Defer(w, s) ==
  LET r == run[s]
      claim == ev[s]["e1"]
  IN /\ r.state = "running"
     /\ r.worker = w
     /\ r.until > clock
     /\ claim.state = "claimed"
     /\ claim.worker = w
     /\ claim.until > clock
     /\ claim.gen = r.evGen
     /\ wait[s].state = "absent"
     /\ wait' = [wait EXCEPT ![s] =
          [state |-> "open", digest |-> "d1", session |-> r.session]]
     /\ ev' = [ev EXCEPT ![s]["e1"] = [claim EXCEPT !.state = "deferred",
          !.worker = "none", !.until = 0]]
     /\ run' = [run EXCEPT ![s] = [IdleRun EXCEPT !.gen = r.gen, !.session = r.session]]
     /\ UNCHANGED <<clock, applied, effects>>

Answer(s, approve) ==
  /\ wait[s].state = "open"
  /\ ev[s]["ans"].state = "absent"
  /\ wait' = [wait EXCEPT ![s].state = IF approve THEN "approved" ELSE "denied"]
  /\ ev' = [ev EXCEPT ![s]["ans"] =
       [AbsentEvent EXCEPT !.state = "pending", !.session = wait[s].session]]
  /\ UNCHANGED <<clock, run, applied, effects>>

RecheckConsume(w, s) ==
  LET r == run[s]
      claim == ev[s]["ans"]
  IN /\ r.state = "running"
     /\ r.worker = w
     /\ r.until > clock
     /\ claim.state = "claimed"
     /\ claim.worker = w
     /\ claim.until > clock
     /\ claim.gen = r.evGen
     /\ wait[s].state = "approved"
     /\ wait[s].digest = "d1"
     /\ wait' = [wait EXCEPT ![s].state = "consumed"]
     /\ UNCHANGED <<clock, ev, run, applied, effects>>

ApplyEffect(w, s) ==
  LET r == run[s]
      claim == ev[s]["ans"]
  IN /\ r.state = "running"
     /\ r.worker = w
     /\ r.until > clock
     /\ claim.state = "claimed"
     /\ claim.worker = w
     /\ claim.until > clock
     /\ claim.gen = r.evGen
     /\ wait[s].state = "consumed"
     /\ applied' = [applied EXCEPT ![s] = TRUE]
     /\ effects' = [effects EXCEPT ![s] = IF applied[s] THEN effects[s] ELSE effects[s] + 1]
     /\ UNCHANGED <<clock, ev, run, wait>>

CompleteAnswer(w, s) ==
  LET r == run[s]
      claim == ev[s]["ans"]
  IN /\ r.state = "running"
     /\ r.worker = w
     /\ r.until > clock
     /\ claim.state = "claimed"
     /\ claim.worker = w
     /\ claim.until > clock
     /\ claim.gen = r.evGen
     /\ wait[s].state = "consumed"
     /\ applied[s]
     /\ ev' = [ev EXCEPT ![s]["ans"] = [claim EXCEPT !.state = "done",
          !.worker = "none", !.until = 0]]
     /\ run' = [run EXCEPT ![s] = [IdleRun EXCEPT !.gen = r.gen, !.session = r.session]]
     /\ UNCHANGED <<clock, wait, applied, effects>>

RecheckDeny(s) ==
  /\ wait[s].state \in {"open", "approved"}
  /\ wait' = [wait EXCEPT ![s].state = "invalidated"]
  /\ UNCHANGED <<clock, ev, run, applied, effects>>

DeniedResume(w, s) ==
  LET r == run[s]
      claim == ev[s]["ans"]
  IN /\ r.state = "running"
     /\ r.worker = w
     /\ r.until > clock
     /\ claim.state = "claimed"
     /\ claim.worker = w
     /\ claim.until > clock
     /\ claim.gen = r.evGen
     /\ wait[s].state \in {"invalidated", "denied"}
     /\ ev' = [ev EXCEPT ![s]["ans"] = [claim EXCEPT !.state = "failed",
          !.worker = "none", !.until = 0]]
     /\ run' = [run EXCEPT ![s] = [IdleRun EXCEPT !.gen = r.gen, !.session = r.session]]
     /\ UNCHANGED <<clock, wait, applied, effects>>

Recover(w, s) ==
  /\ run[s].state = "running"
  /\ run[s].until <= clock
  /\ run[s].gen < MaxGen
  /\ run' = [run EXCEPT ![s] = [run[s] EXCEPT !.gen = run[s].gen + 1,
       !.worker = w, !.until = clock + Lease]]
  /\ UNCHANGED <<clock, ev, wait, applied, effects>>

Crash ==
  /\ \E s \in Scopes:
       /\ run' = [run EXCEPT ![s] = [run[s] EXCEPT !.state = "idle",
            !.worker = "none", !.until = 0]]
       /\ ev' = [ev EXCEPT ![s] =
            [e \in Events |-> IF ev[s][e].state = "claimed"
             THEN [ev[s][e] EXCEPT !.state = "pending", !.worker = "none", !.until = 0]
             ELSE ev[s][e]]]
       /\ UNCHANGED <<clock, wait, applied, effects>>

Tick ==
  /\ clock < MaxClock
  /\ clock' = clock + 1
  /\ UNCHANGED <<ev, run, wait, applied, effects>>

Idle == UNCHANGED vars

Next ==
  \/ \E s \in Scopes: Submit(s)
  \/ \E w \in Workers, s \in Scopes, e \in Events: Claim(w, s, e)
  \/ \E w \in Workers, s \in Scopes, e \in Events: StartRun(w, s, e)
  \/ \E w \in Workers, s \in Scopes: Defer(w, s)
  \/ \E s \in Scopes, a \in BOOLEAN: Answer(s, a)
  \/ \E w \in Workers, s \in Scopes: RecheckConsume(w, s)
  \/ \E w \in Workers, s \in Scopes: ApplyEffect(w, s)
  \/ \E w \in Workers, s \in Scopes: CompleteAnswer(w, s)
  \/ \E s \in Scopes: RecheckDeny(s)
  \/ \E w \in Workers, s \in Scopes: DeniedResume(w, s)
  \/ \E w \in Workers, s \in Scopes: Recover(w, s)
  \/ Crash
  \/ Tick
  \/ Idle

Spec == Init /\ [][Next]_vars

(* The answer event exists only after an answer; it carries the waiting session. *)
AnswerWakes ==
  \A s \in Scopes:
    ev[s]["ans"].state /= "absent" => wait[s].state /= "absent"
      /\ ev[s]["ans"].session = wait[s].session

(* consume happens only for the opened operation digest. *)
ConsumeBound ==
  \A s \in Scopes:
    wait[s].state \in {"consumed"} => wait[s].digest = "d1"

DeniedNoEffect ==
  \A s \in Scopes: wait[s].state = "denied" => effects[s] = 0

InvalidatedNoEffect ==
  \A s \in Scopes: wait[s].state = "invalidated" => effects[s] = 0

(* The effect is applied at most once, and only after consume. *)
EffectOnce == \A s \in Scopes: effects[s] <= 1

EffectAfterConsume ==
  \A s \in Scopes: effects[s] = 1 => wait[s].state = "consumed"

(* A completed answer implies consume + receipt. *)
DoneAfterReceipt ==
  \A s \in Scopes:
    ev[s]["ans"].state = "done" => wait[s].state = "consumed" /\ applied[s]

(* One live Run per scope. *)
OneRun ==
  \A s \in Scopes:
    run[s].state = "running" => run[s].worker /= "none"

CheckClock == clock <= MaxClock

=============================================================================
