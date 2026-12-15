-------------------------- MODULE ChiefRecovery --------------------------
\* End-to-end environment recovery per Todo: anomaly, grant match, repair, recheck,
\* Worker resume, receipt, then completion or a person's decision. The repair
\* executor is abstracted to the outcomes ChiefEnvironment proves.
EXTENDS Naturals
CONSTANT Bug
Todos == {"a","b"}
VARIABLES health, drifts, grant, repair, fresh, wrote, basis, repairs,
          send, delivered, dup, sends, worker, decision, status
vars == <<health,drifts,grant,repair,fresh,wrote,basis,repairs,send,delivered,dup,sends,worker,decision,status>>
rep == <<repair,fresh,wrote,basis,repairs>>
snd == <<send,delivered,dup,sends>>

Init ==
  /\ health=[t \in Todos |-> "ok"] /\ drifts=[t \in Todos |-> 0]
  /\ grant=[t \in Todos |-> "none"]
  /\ repair=[t \in Todos |-> "none"] /\ fresh=[t \in Todos |-> FALSE] /\ wrote=[t \in Todos |-> FALSE]
  /\ basis=[t \in Todos |-> TRUE] /\ repairs=[t \in Todos |-> 0]
  /\ send=[t \in Todos |-> "none"] /\ delivered=[t \in Todos |-> FALSE] /\ dup=[t \in Todos |-> FALSE]
  /\ sends=[t \in Todos |-> 0]
  /\ worker=[t \in Todos |-> "running"] /\ decision=[t \in Todos |-> "none"] /\ status=[t \in Todos |-> "active"]

Active(t) == status[t]="active" /\ decision[t]#"open"
\* prepare_action: one unresolved action per Todo.
Free(t) == repair[t]#"unknown" /\ send[t]#"unknown"

\* The Worker's environment fails its doctor check and the Worker blocks.
Drift(t) ==
  /\ health[t]="ok" /\ drifts[t]<1
  /\ health'=[health EXCEPT ![t]="drift"] /\ drifts'=[drifts EXCEPT ![t]=@+1]
  /\ worker'=[worker EXCEPT ![t]=IF @="running" THEN "blocked" ELSE @]
  /\ UNCHANGED <<grant,rep,snd,decision,status>>

\* The Chief decides `repair`; begin_action rechecks the Todo's own active grant.
BeginRepair(t) ==
  /\ Active(t) /\ Free(t) /\ repairs[t]<2
  /\ Bug="noGrantCheck" \/ grant[t]="active"
  /\ repair'=[repair EXCEPT ![t]="unknown"] /\ fresh'=[fresh EXCEPT ![t]=TRUE]
  /\ wrote'=[wrote EXCEPT ![t]=FALSE] /\ basis'=[basis EXCEPT ![t]=grant[t]="active"]
  /\ repairs'=[repairs EXCEPT ![t]=@+1]
  /\ UNCHANGED <<health,drifts,grant,snd,worker,decision,status>>

\* First attempt, or a requeued attempt whose recheck still finds the grant active.
Install(t) ==
  /\ repair[t]="unknown" /\ (fresh[t] \/ grant[t]="active")
  /\ health' \in {health, [health EXCEPT ![t]="ok"]}
  /\ wrote'=[wrote EXCEPT ![t]=TRUE] /\ fresh'=[fresh EXCEPT ![t]=FALSE]
  /\ UNCHANGED <<drifts,grant,repair,basis,repairs,snd,worker,decision,status>>
\* After-doctor or repair_status sees the granted artifact healthy.
RepairConfirmed(t) ==
  /\ repair[t]="unknown" /\ health[t]="ok"
  /\ repair'=[repair EXCEPT ![t]="confirmed"]
  /\ UNCHANGED <<health,drifts,grant,fresh,wrote,basis,repairs,snd,worker,decision,status>>
\* Preflight refusal; the code can only tell a first attempt (`fresh`), not whether a write happened.
RepairAbsent(t) ==
  /\ repair[t]="unknown" /\ (Bug="absentOnRetry" \/ fresh[t])
  /\ repair'=[repair EXCEPT ![t]="absent"] /\ fresh'=[fresh EXCEPT ![t]=FALSE]
  /\ UNCHANGED <<health,drifts,grant,wrote,basis,repairs,snd,worker,decision,status>>

\* The Chief resumes the Worker with an ordinary journal send.
BeginSend(t) ==
  /\ Active(t) /\ sends[t]<2
  /\ IF Bug="parallelActions" THEN send[t]#"unknown" ELSE Free(t)
  /\ Bug="resendUnknown" \/ send[t]#"unknown"
  /\ send'=[send EXCEPT ![t]="unknown"] /\ sends'=[sends EXCEPT ![t]=@+1]
  /\ dup'=[dup EXCEPT ![t]=@ \/ (send[t]="unknown" /\ delivered[t])]
  /\ delivered'=[delivered EXCEPT ![t]=FALSE]
  /\ UNCHANGED <<health,drifts,grant,rep,worker,decision,status>>
BeginResend(t) ==
  /\ Bug="resendUnknown" /\ Active(t) /\ send[t]="unknown" /\ sends[t]<2
  /\ sends'=[sends EXCEPT ![t]=@+1] /\ dup'=[dup EXCEPT ![t]=@ \/ delivered[t]]
  /\ UNCHANGED <<health,drifts,grant,rep,send,delivered,worker,decision,status>>
Deliver(t) ==
  /\ send[t]="unknown" /\ ~delivered[t] /\ delivered'=[delivered EXCEPT ![t]=TRUE]
  /\ worker'=[worker EXCEPT ![t]=IF @="blocked" /\ health[t]="ok" THEN "running" ELSE @]
  /\ UNCHANGED <<health,drifts,grant,rep,send,dup,sends,decision,status>>
\* HC receipt, native transcript, or a person's reconcile settles the send by evidence.
SendSettled(t) ==
  /\ send[t]="unknown"
  /\ send'=[send EXCEPT ![t]=IF delivered[t] THEN "confirmed" ELSE "absent"]
  /\ UNCHANGED <<health,drifts,grant,rep,delivered,dup,sends,worker,decision,status>>

WorkerDone(t) ==
  /\ worker[t]="running" /\ health[t]="ok" /\ worker'=[worker EXCEPT ![t]="done"]
  /\ UNCHANGED <<health,drifts,grant,rep,snd,decision,status>>
Ask(t) ==
  /\ status[t]="active" /\ decision[t]="none" /\ decision'=[decision EXCEPT ![t]="open"]
  /\ UNCHANGED <<health,drifts,grant,rep,snd,worker,status>>
\* change_todo completion: explicit evidence, no open decision, no unknown action.
Complete(t) ==
  /\ Active(t) /\ (Bug="completeUnknown" \/ Free(t))
  /\ status'=[status EXCEPT ![t]="completed"]
  /\ UNCHANGED <<health,drifts,grant,rep,snd,worker,decision>>

Answer(t) == decision[t]="open" /\ decision'=[decision EXCEPT ![t]="answered"]
             /\ UNCHANGED <<health,drifts,grant,rep,snd,worker,status>>
Grant(t) == grant[t]="none" /\ grant'=[grant EXCEPT ![t]="active"]
            /\ UNCHANGED <<health,drifts,rep,snd,worker,decision,status>>
Revoke(t) == grant[t]="active" /\ grant'=[grant EXCEPT ![t]="revoked"]
             /\ UNCHANGED <<health,drifts,rep,snd,worker,decision,status>>
PersonFix(t) == health[t]="drift" /\ health'=[health EXCEPT ![t]="ok"]
                /\ UNCHANGED <<drifts,grant,rep,snd,worker,decision,status>>
Done == \A t \in Todos: status[t]="completed" /\ UNCHANGED vars

Next == Done \/ \E t \in Todos:
  \/ Drift(t) \/ BeginRepair(t) \/ Install(t) \/ RepairConfirmed(t) \/ RepairAbsent(t)
  \/ BeginSend(t) \/ BeginResend(t) \/ Deliver(t) \/ SendSettled(t) \/ WorkerDone(t)
  \/ Ask(t) \/ Complete(t) \/ Answer(t) \/ Grant(t) \/ Revoke(t) \/ PersonFix(t)
Spec == Init /\ [][Next]_vars

TypeOK ==
  /\ health \in [Todos -> {"ok","drift"}] /\ grant \in [Todos -> {"none","active","revoked"}]
  /\ repair \in [Todos -> {"none","unknown","confirmed","absent"}]
  /\ send \in [Todos -> {"none","unknown","confirmed","absent"}]
  /\ worker \in [Todos -> {"running","blocked","done"}]
  /\ decision \in [Todos -> {"none","open","answered"}] /\ status \in [Todos -> {"active","completed"}]
RepairOnlyInGrant == \A t \in Todos: basis[t]
OneUnresolved == \A t \in Todos: ~(repair[t]="unknown" /\ send[t]="unknown")
NoBlindResend == \A t \in Todos: ~dup[t]
AbsentMeansUnwritten == \A t \in Todos: repair[t]="absent" => ~wrote[t]
NoUnknownCompletion == \A t \in Todos: status[t]="completed" => repair[t]#"unknown" /\ send[t]#"unknown"
\* A Todo with an unresolved action never blocks the other Todo.
Independent == \A t \in Todos: (Active(t) /\ Free(t) /\ sends[t]<2) => ENABLED BeginSend(t)
=============================================================================
