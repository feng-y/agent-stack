----------------------- MODULE ChiefNotification -----------------------
EXTENDS Naturals
CONSTANT ShowBlock
VARIABLES phase, epoch, claimed, event, disposition
vars == <<phase,epoch,claimed,event,disposition>>
Init == /\ phase="idle" /\ epoch=0 /\ claimed=FALSE
        /\ event="pending" /\ disposition="none"
Take ==
  /\ phase="idle" /\ event="pending" /\ epoch<2
  /\ phase'="sending" /\ epoch'=epoch+1 /\ event'="attached" /\ claimed'=FALSE
  /\ UNCHANGED disposition
Receipt ==
  /\ phase="sending" /\ phase'="awaiting"
  /\ UNCHANGED <<epoch,claimed,event,disposition>>
Lost ==
  /\ phase \in {"sending","awaiting"}
  /\ phase' = IF epoch=2 /\ ShowBlock THEN "blocked" ELSE "uncertain"
  /\ UNCHANGED <<epoch,claimed,event,disposition>>
Claim(e) ==
  /\ phase \in {"sending","awaiting","uncertain","blocked"} /\ e=epoch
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
Done == phase \in {"blocked","settled"} /\ UNCHANGED vars
Next == Take \/ Receipt \/ Lost \/ Supersede \/ Done \/
        (\E e \in 1..2: Claim(e)) \/ (\E d \in {"visible","quiet"}: Settle(d))
Spec == Init /\ [][Next]_vars
TypeOK == /\ phase \in {"idle","sending","awaiting","uncertain","blocked","running","settled"}
          /\ epoch \in 0..2 /\ claimed \in BOOLEAN
          /\ event \in {"pending","attached","handled"}
          /\ disposition \in {"none","visible","quiet"}
NoEventLoss == /\ (phase="idle" <=> event="pending")
               /\ (phase \in {"sending","awaiting","uncertain","blocked","running"} <=> event="attached")
               /\ (phase="settled" <=> event="handled")
StaleWakeFenced == \A e \in 1..2: e#epoch => ~(ENABLED Claim(e))
ClaimBeforeSettle == phase="settled" => claimed
DurableDisposition == (event="handled") <=> (disposition \in {"visible","quiet"})
BoundedSupersession == epoch=2 => ~(ENABLED Supersede)
NoSilentExhaustion == ~(epoch=2 /\ phase="uncertain" /\ ~claimed)
BlockedRetainsFeedback == phase="blocked" => epoch=2 /\ ~claimed /\ event="attached" /\ disposition="none"
========================================================================
