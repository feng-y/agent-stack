--------------------------- MODULE ChiefWake ---------------------------
EXTENDS Naturals, FiniteSets
CONSTANT Events
VARIABLES phase, mode, generation, wakeGen, claimed, retries,
          seen, pending, batch, handled, notified
vars == <<phase, mode, generation, wakeGen, claimed, retries,
          seen, pending, batch, handled, notified>>
Init ==
  /\ phase = "idle" /\ mode = "auto"
  /\ generation = 0 /\ wakeGen = 0
  /\ claimed = FALSE /\ retries = 0
  /\ seen = {} /\ pending = {} /\ batch = {} /\ handled = {} /\ notified = {}
Enqueue(e) ==
  /\ e \in Events \ seen
  /\ seen' = seen \cup {e} /\ pending' = pending \cup {e}
  /\ UNCHANGED <<phase,mode,generation,wakeGen,claimed,retries,batch,handled,notified>>
Take ==
  /\ phase = "idle" /\ mode = "auto" /\ pending # {}
  /\ phase' = "sending" /\ wakeGen' = generation
  /\ batch' = pending /\ pending' = {} /\ claimed' = FALSE /\ retries' = 0
  /\ UNCHANGED <<mode,generation,seen,handled,notified>>
Receipt ==
  /\ phase = "sending" /\ phase' = "awaiting"
  /\ UNCHANGED <<mode,generation,wakeGen,claimed,retries,seen,pending,batch,handled,notified>>
TransportLost ==
  /\ phase \in {"sending","awaiting"} /\ phase' = "uncertain"
  /\ UNCHANGED <<mode,generation,wakeGen,claimed,retries,seen,pending,batch,handled,notified>>
Claim(g) ==
  /\ phase \in {"sending","awaiting","uncertain"} /\ mode = "auto"
  /\ g = generation /\ wakeGen = g
  /\ phase' = "running" /\ claimed' = TRUE
  /\ UNCHANGED <<mode,generation,wakeGen,retries,seen,pending,batch,handled,notified>>
NotDelivered ==
  /\ phase \in {"sending","awaiting","uncertain"} /\ ~claimed
  /\ phase' = "idle" /\ pending' = pending \cup batch /\ batch' = {}
  /\ UNCHANGED <<mode,generation,wakeGen,claimed,retries,seen,handled,notified>>
TurnEnded ==
  /\ phase = "running" /\ phase' = "uncertain"
  /\ UNCHANGED <<mode,generation,wakeGen,claimed,retries,seen,pending,batch,handled,notified>>
Recover ==
  /\ phase = "uncertain" /\ claimed /\ mode = "auto" /\ retries < 2
  /\ phase' = "sending" /\ retries' = retries + 1
  /\ UNCHANGED <<mode,generation,wakeGen,claimed,seen,pending,batch,handled,notified>>
Pause ==
  /\ mode = "auto" /\ mode' = "manual"
  /\ UNCHANGED <<phase,generation,wakeGen,claimed,retries,seen,pending,batch,handled,notified>>
Resume ==
  /\ mode = "manual" /\ mode' = "auto"
  /\ UNCHANGED <<phase,generation,wakeGen,claimed,retries,seen,pending,batch,handled,notified>>
Replace ==
  /\ mode = "manual" /\ generation = 0
  /\ generation' = 1 /\ wakeGen' = 1 /\ mode' = "auto"
  /\ phase' = "idle" /\ claimed' = FALSE /\ retries' = 0
  /\ pending' = pending \cup batch /\ batch' = {}
  /\ UNCHANGED <<seen,handled,notified>>
Settle(g) ==
  /\ phase = "running" /\ g = generation /\ wakeGen = g
  /\ phase' = "idle" /\ batch' = {}
  /\ handled' = handled \cup batch /\ notified' = notified \cup batch
  /\ UNCHANGED <<mode,generation,wakeGen,claimed,retries,seen,pending>>
Next == (\E e \in Events: Enqueue(e)) \/ Take \/ Receipt \/ TransportLost
        \/ (\E g \in 0..1: Claim(g) \/ Settle(g))
        \/ NotDelivered \/ TurnEnded \/ Recover \/ Pause \/ Resume \/ Replace
Spec == Init /\ [][Next]_vars
TypeOK == /\ phase \in {"idle","sending","awaiting","uncertain","running"}
          /\ mode \in {"auto","manual"} /\ generation \in 0..1 /\ wakeGen \in 0..1
          /\ claimed \in BOOLEAN /\ retries \in 0..2
          /\ seen \subseteq Events /\ pending \subseteq Events /\ batch \subseteq Events
          /\ handled \subseteq Events /\ notified \subseteq Events
NoEventLoss == seen = pending \cup batch \cup handled
SingleDisposition == /\ pending \cap batch = {} /\ pending \cap handled = {}
                     /\ batch \cap handled = {}
CurrentOwner == phase # "idle" => wakeGen = generation
BatchExists == (phase = "idle") <=> (batch = {})
ClaimRequired == phase = "running" => claimed
AtomicNotification == handled = notified
StaleGenerationBlocked == generation = 1 => ~(ENABLED Claim(0) \/ ENABLED Settle(0))
=============================================================================
