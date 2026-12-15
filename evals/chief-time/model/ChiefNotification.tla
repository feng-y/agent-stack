----------------------- MODULE ChiefNotification -----------------------
EXTENDS Naturals
VARIABLES phase, epoch, claimed, event, disposition
vars == <<phase,epoch,claimed,event,disposition>>
Init == /\ phase="idle" /\ epoch=0 /\ claimed=FALSE
        /\ event="pending" /\ disposition="none"
Take ==
  /\ phase="idle" /\ event="pending" /\ epoch<2
  /\ phase'="sending" /\ epoch'=epoch+1 /\ event'="attached" /\ claimed'=FALSE
  /\ UNCHANGED disposition
Lost ==
  /\ phase="sending" /\ phase'="uncertain"
  /\ UNCHANGED <<epoch,claimed,event,disposition>>
Claim(e) ==
  /\ phase \in {"sending","uncertain"} /\ e=epoch
  /\ phase'="running" /\ claimed'=TRUE
  /\ UNCHANGED <<epoch,event,disposition>>
Supersede ==
  /\ phase="uncertain" /\ ~claimed /\ epoch=1
  /\ phase'="idle" /\ event'="pending"
  /\ UNCHANGED <<epoch,claimed,disposition>>
Settle(d) ==
  /\ phase="running" /\ claimed /\ d \in {"visible","quiet"}
  /\ phase'="settled" /\ event'="handled" /\ disposition'=d
  /\ UNCHANGED <<epoch,claimed>>
Done == phase="settled" /\ UNCHANGED vars
Next == Take \/ Lost \/ Supersede \/ Done \/
        (\E e \in 1..2: Claim(e)) \/ (\E d \in {"visible","quiet"}: Settle(d))
Spec == Init /\ [][Next]_vars
TypeOK == /\ phase \in {"idle","sending","uncertain","running","settled"}
          /\ epoch \in 0..2 /\ claimed \in BOOLEAN
          /\ event \in {"pending","attached","handled"}
          /\ disposition \in {"none","visible","quiet"}
NoEventLoss == /\ (phase="idle" <=> event="pending")
               /\ (phase \in {"sending","uncertain","running"} <=> event="attached")
               /\ (phase="settled" <=> event="handled")
StaleWakeFenced == \A e \in 1..2: e#epoch => ~(ENABLED Claim(e))
ClaimBeforeSettle == phase="settled" => claimed
DurableDisposition == (event="handled") <=> (disposition \in {"visible","quiet"})
BoundedSupersession == epoch=2 => ~(ENABLED Supersede)
========================================================================
