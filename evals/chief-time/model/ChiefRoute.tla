-------------------------- MODULE ChiefRoute --------------------------
EXTENDS Naturals
VARIABLES route, generation, oldLive, proof, mode, mail, target, effects, receipt, event
vars == <<route,generation,oldLive,proof,mode,mail,target,effects,receipt,event>>
Init ==
  /\ route=0 /\ generation=0 /\ oldLive=TRUE /\ proof="none"
  /\ mode="auto" /\ mail="none" /\ target=0 /\ effects=0 /\ receipt="none" /\ event=FALSE
Queue ==
  /\ mail="none" /\ mail'="queued" /\ target'=route
  /\ mode'="manual"
  /\ UNCHANGED <<route,generation,oldLive,proof,effects,receipt,event>>
Lose ==
  /\ oldLive /\ route=0 /\ oldLive'=FALSE
  /\ UNCHANGED <<route,generation,proof,mode,mail,target,effects,receipt,event>>
Find(p) ==
  /\ ~oldLive /\ route=0 /\ p \in {"exact","member","ambiguous"}
  /\ proof'=p
  /\ UNCHANGED <<route,generation,oldLive,mode,mail,target,effects,receipt,event>>
Rebind ==
  /\ route=0 /\ ~oldLive /\ proof \in {"exact","member"}
  /\ route'=1 /\ generation'=1 /\ event'=TRUE
  /\ target'=IF mail="queued" THEN 1 ELSE target
  /\ UNCHANGED <<oldLive,proof,mode,mail,effects,receipt>>
Invoke(g,r) ==
  /\ mail="queued" /\ g=generation /\ r=route /\ target=route
  /\ (route=1 \/ oldLive)
  /\ mail'="unknown" /\ effects' \in {effects,effects+1}
  /\ UNCHANGED <<route,generation,oldLive,proof,mode,target,receipt,event>>
Confirm ==
  /\ mail="unknown" /\ effects=1
  /\ mail'="confirmed" /\ receipt'="actual"
  /\ UNCHANGED <<route,generation,oldLive,proof,mode,target,effects,event>>
Absent ==
  /\ mail="unknown" /\ effects=0
  /\ mail'="queued" /\ target'=route
  /\ UNCHANGED <<route,generation,oldLive,proof,mode,effects,receipt,event>>
Done ==
  /\ mail="confirmed" /\ UNCHANGED vars
Next == Queue \/ Lose \/ Rebind \/ Confirm \/ Absent \/ Done \/
        (\E p \in {"exact","member","ambiguous"}: Find(p)) \/
        (\E g \in 0..1, r \in 0..1: Invoke(g,r))
Spec == Init /\ [][Next]_vars
TypeOK == /\ route \in 0..1 /\ generation \in 0..1 /\ target \in 0..1
          /\ oldLive \in BOOLEAN /\ proof \in {"none","exact","member","ambiguous"}
          /\ mail \in {"none","queued","unknown","confirmed"} /\ effects \in Nat
          /\ receipt \in {"none","actual"} /\ mode \in {"auto","manual"} /\ event \in BOOLEAN
NoDuplicate == effects<=1
UnknownNeverReplayed == mail="unknown" => \A g,r \in 0..1: ~(ENABLED Invoke(g,r))
QueuedFollowsMember == mail="queued" => target=route
ConfirmedHasProof == mail="confirmed" => effects=1 /\ receipt="actual"
OldOwnerFenced == route=1 => \A r \in 0..1: ~(ENABLED Invoke(0,r))
AmbiguousNotAdopted == proof="ambiguous" => route=0
RecoveryEvent == route=1 => event
=============================================================================
