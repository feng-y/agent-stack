---- MODULE OutboxResend ----
(* Negative control: a second send from unconfirmed must violate OneEffect. *)
EXTENDS Naturals
VARIABLES msg, effects
vars == <<msg, effects>>
Init == msg = "absent" /\ effects = 0
Enqueue == /\ msg = "absent" /\ msg' = "pending" /\ UNCHANGED effects
Unknown == /\ msg = "pending" /\ msg' = "unconfirmed" /\ effects' = effects + 1
Resend == /\ msg \in {"pending", "unconfirmed"} /\ msg' = "sent" /\ effects' = effects + 1
Idle == UNCHANGED vars
Next == Enqueue \/ Unknown \/ Resend \/ Idle
Spec == Init /\ [][Next]_vars
OneEffect == effects <= 1
====
