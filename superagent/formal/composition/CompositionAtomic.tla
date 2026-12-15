--------------------------- MODULE CompositionAtomic ---------------------------
(*
  Cross-component composition for X01, X03, X04, X05 and X06.

  One scope has a work event and (after a follow-up) a timer occurrence event. A Run must
  hold the event claim and the scope's single Run lease with the same generation it started
  with. Completion is one atomic transition: memory entry, outbox enqueue, event done and
  Run release together. A crash loses claims but not durable events, memory, outbox or
  timer state; the recovered Run can only settle under a new claim generation. The timer
  delivery writes its occurrence event and advances the timer in the same transition, and
  the follow-up event inherits the work session. Outbox sends are separate: an unknown
  outcome blocks resend until status reconciliation, and reported follows confirmed sent.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Workers, Lease, MaxClock, MaxGen

Events == {"e1", "tim"}
Sessions == {"A", "B"}
EventStates == {"absent", "pending", "claimed", "done"}
OutboxStates == {"absent", "pending", "inflight", "sent", "unconfirmed", "failed"}
TimerStates == {"absent", "due", "delivered"}

VARIABLES clock, ev, run, mem, outbox, effects, timer, lastSession

vars == <<clock, ev, run, mem, outbox, effects, timer, lastSession>>

AbsentEvent == [state |-> "absent", gen |-> 0, worker |-> "none", until |-> 0, session |-> "none"]
IdleRun == [state |-> "idle", gen |-> 0, worker |-> "none", until |-> 0, session |-> "none", evGen |-> 0]
AbsentOutbox == [state |-> "absent", reported |-> FALSE, delivered |-> FALSE]

Init ==
  /\ clock = 0
  /\ ev = [s \in Scopes |-> [e \in Events |-> AbsentEvent]]
  /\ run = [s \in Scopes |-> IdleRun]
  /\ mem = [s \in Scopes |-> [e \in Events |-> FALSE]]
  /\ outbox = [s \in Scopes |-> AbsentOutbox]
  /\ effects = [s \in Scopes |-> 0]
  /\ timer = [s \in Scopes |-> "absent"]
  /\ lastSession = [s \in Scopes |-> "none"]

TypeOK ==
  /\ clock \in 0..MaxClock
  /\ ev \in [Scopes -> [Events -> [state : EventStates, gen : 0..MaxGen,
       worker : (Workers \cup {"none"}), until : 0..MaxClock + Lease,
       session : (Sessions \cup {"none"})]]]
  /\ run \in [Scopes -> [state : {"idle", "running"}, gen : 0..MaxGen,
       worker : (Workers \cup {"none"}), until : 0..MaxClock + Lease,
       session : (Sessions \cup {"none"}), evGen : 0..MaxGen]]
  /\ mem \in [Scopes -> [Events -> BOOLEAN]]
  /\ outbox \in [Scopes -> [state : OutboxStates, reported : BOOLEAN, delivered : BOOLEAN]]
  /\ effects \in [Scopes -> 0..1]
  /\ timer \in [Scopes -> TimerStates]
  /\ lastSession \in [Scopes -> (Sessions \cup {"none"})]

Submit(s) ==
  /\ ev[s]["e1"].state = "absent"
  /\ ev' = [ev EXCEPT ![s]["e1"] =
       [AbsentEvent EXCEPT !.state = "pending", !.session = "A"]]
  /\ UNCHANGED <<clock, run, mem, outbox, effects, timer, lastSession>>

ScheduleFollowUp(s) ==
  /\ timer[s] = "absent"
  /\ lastSession[s] /= "none"
  /\ timer' = [timer EXCEPT ![s] = "due"]
  /\ UNCHANGED <<clock, ev, run, mem, outbox, effects, lastSession>>

DeliverTimer(s) ==
  /\ timer[s] = "due"
  /\ ev[s]["tim"].state = "absent"
  /\ timer' = [timer EXCEPT ![s] = "delivered"]
  /\ ev' = [ev EXCEPT ![s]["tim"] =
       [AbsentEvent EXCEPT !.state = "pending", !.session = lastSession[s]]]
  /\ UNCHANGED <<clock, run, mem, outbox, effects, lastSession>>

Claim(w, s, e) ==
  /\ ev[s][e].state = "pending" \/ (ev[s][e].state = "claimed" /\ ev[s][e].until <= clock)
  /\ ev[s][e].gen < MaxGen
  /\ ev' = [ev EXCEPT ![s][e] = [ev[s][e] EXCEPT
       !.state = "claimed", !.gen = ev[s][e].gen + 1,
       !.worker = w, !.until = clock + Lease]]
  /\ UNCHANGED <<clock, run, mem, outbox, effects, timer, lastSession>>

StartRun(w, s, e) ==
  /\ ev[s][e].state = "claimed"
  /\ ev[s][e].worker = w
  /\ ev[s][e].until > clock
  /\ run[s].state = "idle"
  /\ run[s].gen < MaxGen
  /\ run' = [run EXCEPT ![s] =
       [state |-> "running", gen |-> run[s].gen + 1, worker |-> w,
        until |-> clock + Lease, session |-> ev[s][e].session, evGen |-> ev[s][e].gen]]
  /\ UNCHANGED <<clock, ev, mem, outbox, effects, timer, lastSession>>

(* A second worker that finds the scope busy changes nothing. *)
BusyReject(w, s, e) ==
  /\ ev[s][e].state = "claimed"
  /\ ev[s][e].worker = w
  /\ run[s].state = "running"
  /\ UNCHANGED vars

Recover(w, s) ==
  /\ run[s].state = "running"
  /\ run[s].until <= clock
  /\ run[s].gen < MaxGen
  /\ run' = [run EXCEPT ![s] =
       [run[s] EXCEPT !.gen = run[s].gen + 1, !.worker = w,
        !.until = clock + Lease]]
  /\ UNCHANGED <<clock, ev, mem, outbox, effects, timer, lastSession>>

Complete(w, s, e) ==
  LET r == run[s]
      claim == ev[s][e]
  IN /\ r.state = "running"
     /\ r.worker = w
     /\ r.until > clock
     /\ claim.state = "claimed"
     /\ claim.worker = w
     /\ claim.until > clock
     /\ claim.gen = r.evGen
     /\ ev' = [ev EXCEPT ![s][e] = [claim EXCEPT !.state = "done",
          !.worker = "none", !.until = 0]]
     /\ mem' = [mem EXCEPT ![s][e] = TRUE]
     /\ outbox' = [outbox EXCEPT ![s] =
          IF outbox[s].state = "absent"
          THEN [AbsentOutbox EXCEPT !.state = "pending"]
          ELSE outbox[s]]
     /\ run' = [run EXCEPT ![s] = [IdleRun EXCEPT !.gen = r.gen,
          !.session = r.session]]
     /\ IF e = "e1" THEN lastSession' = [lastSession EXCEPT ![s] = r.session]
        ELSE lastSession' = lastSession
     /\ UNCHANGED <<clock, effects, timer>>

Crash ==
  /\ \E s \in Scopes:
       /\ run' = [run EXCEPT ![s] = [run[s] EXCEPT !.state = "idle",
            !.worker = "none", !.until = 0]]
       /\ ev' = [ev EXCEPT ![s] =
            [e \in Events |-> IF ev[s][e].state = "claimed"
             THEN [ev[s][e] EXCEPT !.state = "pending", !.worker = "none", !.until = 0]
             ELSE ev[s][e]]]
       /\ outbox' = [outbox EXCEPT ![s] =
            IF outbox[s].state = "inflight"
            THEN [outbox[s] EXCEPT !.state = "unconfirmed"]
            ELSE outbox[s]]
       /\ UNCHANGED <<clock, mem, effects, timer, lastSession>>

SendExternal(s) ==
  /\ outbox[s].state = "pending"
  /\ ~outbox[s].delivered
  /\ outbox' = [outbox EXCEPT ![s] = [outbox[s] EXCEPT !.state = "inflight", !.delivered = TRUE]]
  /\ effects' = [effects EXCEPT ![s] = effects[s] + 1]
  /\ UNCHANGED <<clock, ev, run, mem, timer, lastSession>>

RecordSent(s) ==
  /\ outbox[s].state = "inflight"
  /\ outbox[s].delivered
  /\ outbox' = [outbox EXCEPT ![s] = [outbox[s] EXCEPT !.state = "sent"]]
  /\ UNCHANGED <<clock, ev, run, mem, effects, timer, lastSession>>

RecordUnknown(s) ==
  /\ outbox[s].state = "inflight"
  /\ outbox[s].delivered
  /\ outbox' = [outbox EXCEPT ![s] = [outbox[s] EXCEPT !.state = "unconfirmed"]]
  /\ UNCHANGED <<clock, ev, run, mem, effects, timer, lastSession>>

SendFailed(s) ==
  /\ outbox[s].state = "pending"
  /\ ~outbox[s].delivered
  /\ outbox' = [outbox EXCEPT ![s] = [outbox[s] EXCEPT !.state = "failed"]]
  /\ UNCHANGED <<clock, ev, run, mem, effects, timer, lastSession>>

Reconcile(s, outcome) ==
  /\ outbox[s].state = "unconfirmed"
  /\ (outcome = "sent" => outbox[s].delivered)
  /\ (outcome = "failed" => ~outbox[s].delivered)
  /\ outbox' = [outbox EXCEPT ![s] = [outbox[s] EXCEPT !.state = outcome]]
  /\ UNCHANGED <<clock, ev, run, mem, effects, timer, lastSession>>

Report(s) ==
  /\ outbox[s].state = "sent"
  /\ ~outbox[s].reported
  /\ outbox' = [outbox EXCEPT ![s].reported = TRUE]
  /\ UNCHANGED <<clock, ev, run, mem, effects, timer, lastSession>>

Tick ==
  /\ clock < MaxClock
  /\ clock' = clock + 1
  /\ UNCHANGED <<ev, run, mem, outbox, effects, timer, lastSession>>

Idle == UNCHANGED vars

Next ==
  \/ \E s \in Scopes: Submit(s)
  \/ \E s \in Scopes: ScheduleFollowUp(s)
  \/ \E s \in Scopes: DeliverTimer(s)
  \/ \E w \in Workers, s \in Scopes, e \in Events: Claim(w, s, e)
  \/ \E w \in Workers, s \in Scopes, e \in Events: StartRun(w, s, e)
  \/ \E w \in Workers, s \in Scopes, e \in Events: BusyReject(w, s, e)
  \/ \E w \in Workers, s \in Scopes: Recover(w, s)
  \/ \E w \in Workers, s \in Scopes, e \in Events: Complete(w, s, e)
  \/ Crash
  \/ \E s \in Scopes: SendExternal(s)
  \/ \E s \in Scopes: RecordSent(s)
  \/ \E s \in Scopes: RecordUnknown(s)
  \/ \E s \in Scopes: SendFailed(s)
  \/ \E s \in Scopes: Reconcile(s, "sent")
  \/ \E s \in Scopes: Reconcile(s, "failed")
  \/ \E s \in Scopes: Report(s)
  \/ Tick
  \/ Idle

Spec == Init /\ [][Next]_vars

(* One active Run per scope, named by the scope's single run slot. *)
OneActiveRun ==
  \A s \in Scopes: run[s].state = "running" => run[s].worker /= "none"

RunLeaseFenced ==
  \A s \in Scopes, e \in Events:
    run[s].state = "running" /\ ev[s][e].state = "claimed" /\ ev[s][e].worker = run[s].worker =>
      ev[s][e].gen >= run[s].evGen

(* Every completed event has its memory entry; e1 also has a durable outbox message. *)
DoneSettled ==
  \A s \in Scopes, e \in Events:
    ev[s][e].state = "done" =>
      /\ mem[s][e]
      /\ (e = "e1" => outbox[s].state /= "absent")

(* A timer occurrence is delivered once, and its done event carries the work session. *)
TimerOnce ==
  \A s \in Scopes:
    timer[s] = "delivered" => ev[s]["tim"].state /= "absent"

TimerEventSession ==
  \A s \in Scopes:
    ev[s]["tim"].state \in {"claimed", "done"} =>
      ev[s]["tim"].session = lastSession[s]

(* Memory and outbox entries stay in their scope. *)
MemoryScope ==
  \A s \in Scopes, e \in Events: mem[s][e] => ev[s][e].state = "done"

OutboxScope ==
  \A s \in Scopes: outbox[s].state /= "absent" => ev[s]["e1"].state = "done"

(* At most one external send outcome; unknown blocks a second send. *)
OneEffect == \A s \in Scopes: effects[s] <= 1

ReportedOnlySent ==
  \A s \in Scopes: outbox[s].reported => outbox[s].state = "sent"

(* A pending or claimed outbox message never claims a receipt. *)
NoEarlyReport ==
  \A s \in Scopes: outbox[s].state \in {"pending", "inflight", "unconfirmed", "failed"} =>
    ~outbox[s].reported

SentHasEffect ==
  \A s \in Scopes: outbox[s].state = "sent" => effects[s] = 1

UnconfirmedKeepsEffect ==
  \A s \in Scopes: outbox[s].state = "unconfirmed" => ~outbox[s].reported

ClaimShape ==
  \A s \in Scopes, e \in Events:
    ev[s][e].state = "claimed" => ev[s][e].worker /= "none" /\ ev[s][e].until > 0

CheckClock == clock <= MaxClock

=============================================================================
