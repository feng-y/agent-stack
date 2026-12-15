-------------------------- MODULE ChiefGate --------------------------
EXTENDS Naturals
VARIABLES upstream, decision, rev, manual, action, aRev, proved, completed, other
vars == <<upstream,decision,rev,manual,action,aRev,proved,completed,other>>
Eligible == upstream /\ decision#"pending" /\ ~manual /\ ~completed
Init ==
  /\ upstream=FALSE /\ decision="none" /\ rev=0 /\ manual=FALSE
  /\ action="none" /\ aRev=0 /\ proved=FALSE /\ completed=FALSE /\ other=FALSE
ParentDone ==
  /\ ~upstream /\ upstream'=TRUE
  /\ UNCHANGED <<decision,rev,manual,action,aRev,proved,completed,other>>
ParentReopen ==
  /\ upstream /\ upstream'=FALSE
  /\ action'=IF action="prepared" THEN "cancelled" ELSE action
  /\ UNCHANGED <<decision,rev,manual,aRev,proved,completed,other>>
Ask ==
  /\ Eligible /\ rev<3
  /\ decision'="pending" /\ rev'=rev+1
  /\ action'=IF action="prepared" THEN "cancelled" ELSE action
  /\ UNCHANGED <<upstream,manual,aRev,proved,completed,other>>
Answer(v) ==
  /\ decision="pending" /\ v=rev /\ rev<3 /\ ~completed
  /\ decision'="answered" /\ rev'=rev+1
  /\ UNCHANGED <<upstream,manual,action,aRev,proved,completed,other>>
Revise ==
  /\ rev<3 /\ rev'=rev+1 /\ decision'="none"
  /\ action'=IF action="prepared" THEN "cancelled" ELSE action
  /\ proved'=FALSE /\ completed'=FALSE
  /\ UNCHANGED <<upstream,manual,aRev,other>>
Pause ==
  /\ ~manual /\ manual'=TRUE
  /\ action'=IF action="prepared" THEN "cancelled" ELSE action
  /\ UNCHANGED <<upstream,decision,rev,aRev,proved,completed,other>>
Resume ==
  /\ manual /\ manual'=FALSE
  /\ UNCHANGED <<upstream,decision,rev,action,aRev,proved,completed,other>>
Prepare ==
  /\ Eligible /\ action \in {"none","cancelled"}
  /\ action'="prepared" /\ aRev'=rev
  /\ UNCHANGED <<upstream,decision,rev,manual,proved,completed,other>>
Invoke(v) ==
  /\ Eligible /\ action="prepared" /\ aRev=rev /\ v=rev
  /\ action'="inflight"
  /\ UNCHANGED <<upstream,decision,rev,manual,aRev,proved,completed,other>>
Confirm ==
  /\ action="inflight" /\ action'="confirmed"
  /\ UNCHANGED <<upstream,decision,rev,manual,aRev,proved,completed,other>>
Evidence ==
  /\ Eligible /\ ~proved /\ proved'=TRUE
  /\ UNCHANGED <<upstream,decision,rev,manual,action,aRev,completed,other>>
Complete ==
  /\ Eligible /\ proved /\ action#"inflight"
  /\ completed'=TRUE /\ action'=IF action="prepared" THEN "cancelled" ELSE action
  /\ UNCHANGED <<upstream,decision,rev,manual,aRev,proved,other>>
IndependentProgress ==
  /\ ~other /\ other'=TRUE
  /\ UNCHANGED <<upstream,decision,rev,manual,action,aRev,proved,completed>>
Next == ParentDone \/ ParentReopen \/ Ask \/ Revise \/ Pause \/ Resume \/
        Prepare \/ Confirm \/ Evidence \/ Complete \/ IndependentProgress \/
        (\E v \in 0..3: Answer(v) \/ Invoke(v))
Spec == Init /\ [][Next]_vars
TypeOK == /\ upstream \in BOOLEAN /\ decision \in {"none","pending","answered"}
          /\ rev \in 0..3 /\ manual \in BOOLEAN
          /\ action \in {"none","prepared","inflight","confirmed","cancelled"}
          /\ aRev \in 0..3 /\ proved \in BOOLEAN /\ completed \in BOOLEAN /\ other \in BOOLEAN
PreparedHasAuthority == action="prepared" => Eligible /\ aRev=rev
BlockedCannotInvoke == ~Eligible => \A v \in 0..3: ~(ENABLED Invoke(v))
StaleCannotInvoke == \A v \in 0..3: v#rev => ~(ENABLED Invoke(v))
StaleCannotAnswer == \A v \in 0..3: v#rev => ~(ENABLED Answer(v))
CompletedHasEvidence == completed => proved /\ decision#"pending"
IndependentNotBlocked == ~other => ENABLED IndependentProgress
=============================================================================
