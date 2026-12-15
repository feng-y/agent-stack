-------------------------- MODULE ChiefArtifact --------------------------
EXTENDS Naturals, FiniteSets
CONSTANT Bug
ASSUME Bug \in {"none","reresolve","labelOnly","profileLock","textRefusal","parentLock","statusNoLock"}
Profiles == {"p1","p2"}
Artifacts == {"A","B","C"}
Label(a) == IF a="C" THEN "v2" ELSE "v1"
GrantedArtifact == "A"
GrantedLabel == "v1"
VARIABLES source, swaps, lock, pc, snap, ran, writer, refused, pending, result, settled
vars == <<source,swaps,lock,pc,snap,ran,writer,refused,pending,result,settled>>

Init ==
  /\ source="A" /\ swaps=0 /\ lock=[p \in Profiles |-> FALSE]
  /\ pc=[p \in Profiles |-> "idle"] /\ snap=[p \in Profiles |-> "-"]
  /\ ran=[p \in Profiles |-> "-"] /\ writer=[p \in Profiles |-> "none"]
  /\ refused=[p \in Profiles |-> FALSE] /\ pending=[p \in Profiles |-> FALSE]
  /\ result=[p \in Profiles |-> "none"] /\ settled="never"

Held(p) == lock[p] \/ (writer[p]="running" /\ Bug#"parentLock")
Free(p) == IF Bug="profileLock" THEN ~Held(p) ELSE \A q \in Profiles: ~Held(q)
Running == {p \in Profiles: writer[p]="running"}
Idle(p) == lock'=[lock EXCEPT ![p]=FALSE] /\ pc'=[pc EXCEPT ![p]="idle"]
           /\ snap'=[snap EXCEPT ![p]="-"]

Swap(a) == swaps<2 /\ a#source /\ source'=a /\ swaps'=swaps+1
           /\ UNCHANGED <<lock,pc,snap,ran,writer,refused,pending,result,settled>>

Lock(p) == pc[p]="idle" /\ Free(p) /\ lock'=[lock EXCEPT ![p]=TRUE] /\ pc'=[pc EXCEPT ![p]="locked"]
           /\ UNCHANGED <<source,swaps,snap,ran,writer,refused,pending,result,settled>>
Snapshot(p) == pc[p]="locked" /\ snap'=[snap EXCEPT ![p]=source] /\ pc'=[pc EXCEPT ![p]="snapped"]
               /\ UNCHANGED <<source,swaps,lock,ran,writer,refused,pending,result,settled>>
Check(p) ==
  /\ pc[p]="snapped"
  /\ IF Label(snap[p])=GrantedLabel /\ (Bug="labelOnly" \/ snap[p]=GrantedArtifact)
     THEN pc'=[pc EXCEPT ![p]="checked"] /\ UNCHANGED <<lock,snap>>
     ELSE Idle(p)
  /\ UNCHANGED <<source,swaps,ran,writer,refused,pending,result,settled>>
Run(p) ==
  /\ pc[p]="checked"
  /\ ran'=[ran EXCEPT ![p]=IF Bug="reresolve" THEN source ELSE snap[p]]
  /\ writer'=[writer EXCEPT ![p]="running"] /\ pending'=[pending EXCEPT ![p]=TRUE]
  /\ pc'=[pc EXCEPT ![p]="waiting"]
  /\ UNCHANGED <<source,swaps,lock,snap,refused,result,settled>>
WriterExit(p) ==
  /\ writer[p]="running"
  /\ writer'=[writer EXCEPT ![p]="exited"]
  /\ refused' \in {[refused EXCEPT ![p]=TRUE], [refused EXCEPT ![p]=FALSE]}
  /\ UNCHANGED <<source,swaps,lock,pc,snap,ran,pending,result,settled>>
Timeout(p) ==
  /\ pc[p]="waiting" /\ writer[p]="running"
  /\ writer'=[writer EXCEPT ![p]="exited"] /\ refused'=[refused EXCEPT ![p]=FALSE]
  /\ UNCHANGED <<source,swaps,lock,pc,snap,ran,pending,result,settled>>
Finish(p) ==
  /\ pc[p]="waiting" /\ writer[p]="exited"
  /\ \E failed \in BOOLEAN:
       result'=[result EXCEPT ![p]=
         IF refused[p] THEN "absent"
         ELSE IF failed THEN (IF Bug="textRefusal" THEN "absent" ELSE "unknown")
         ELSE "confirmed"]
  /\ writer'=[writer EXCEPT ![p]="none"] /\ pending'=[pending EXCEPT ![p]=FALSE]
  /\ Idle(p)
  /\ UNCHANGED <<source,swaps,ran,refused,settled>>
Crash(p) == pc[p]#"idle" /\ Idle(p)
            /\ UNCHANGED <<source,swaps,ran,writer,refused,pending,result,settled>>
Status(p) ==
  /\ pc[p]="idle" /\ pending[p]
  /\ (Bug="statusNoLock" \/ Free(p))
  /\ result' \in {[result EXCEPT ![p]="unknown"], [result EXCEPT ![p]="confirmed"]}
  /\ pending'=[pending EXCEPT ![p]=FALSE]
  /\ writer'=[writer EXCEPT ![p]=IF @="exited" THEN "none" ELSE @]
  /\ settled'=IF Running={} THEN "quiet" ELSE "during-write"
  /\ UNCHANGED <<source,swaps,lock,pc,snap,ran,refused>>

Next == (\E a \in Artifacts: Swap(a))
        \/ \E p \in Profiles: Lock(p) \/ Snapshot(p) \/ Check(p) \/ Run(p) \/ WriterExit(p)
                              \/ Timeout(p) \/ Finish(p) \/ Crash(p) \/ Status(p)
Spec == Init /\ [][Next]_vars

TypeOK == /\ source \in Artifacts /\ lock \in [Profiles -> BOOLEAN]
          /\ pc \in [Profiles -> {"idle","locked","snapped","checked","waiting"}]
          /\ writer \in [Profiles -> {"none","running","exited"}]
          /\ result \in [Profiles -> {"none","absent","unknown","confirmed"}]
RunsGrantedBytes == \A p \in Running: ran[p]=GrantedArtifact
OneWriter == Cardinality(Running) <= 1
WriterHoldsLock == \A p \in Running: Held(p)
StatusSeesQuietTarget == settled#"during-write"
AbsentIsRefusal == [][\A p \in Profiles: result'[p]="absent" /\ result[p]#"absent" => refused[p]]_vars
=============================================================================
