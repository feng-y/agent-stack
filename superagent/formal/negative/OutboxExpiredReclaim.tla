---- MODULE OutboxExpiredReclaim ----
(* Negative control: an expired claim is claimed again and the message is resent. *)
EXTENDS Naturals
VARIABLES state, claimUntil, delivered, effects, clock
vars == <<state, claimUntil, delivered, effects, clock>>
Init == state = "pending" /\ claimUntil = 0 /\ delivered = FALSE /\ effects = 0 /\ clock = 0
Claim == /\ state \in {"pending", "claimed"} /\ state' = "claimed"
         /\ claimUntil' = clock + 1 /\ UNCHANGED <<delivered, effects, clock>>
Send == /\ state = "claimed" /\ delivered' = TRUE /\ effects' = effects + 1
        /\ UNCHANGED <<state, claimUntil, clock>>
Tick == /\ clock' = clock + 1 /\ UNCHANGED <<state, claimUntil, delivered, effects>>
Idle == UNCHANGED vars
Next == Claim \/ Send \/ Tick \/ Idle
Spec == Init /\ [][Next]_vars
OneEffect == effects <= 1
====
