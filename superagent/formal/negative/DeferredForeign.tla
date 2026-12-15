---- MODULE DeferredForeign ----
(* Negative control: answer without the scope/owner guard. *)
EXTENDS Naturals, FiniteSets
CONSTANTS Scopes
VARIABLES req
vars == <<req>>
Init == req = [owner |-> "none", state |-> "absent", writer |-> "none"]
Open(s) == /\ req.state = "absent" /\ req' = [owner |-> s, state |-> "open", writer |-> s]
Answer(s) == /\ req.state = "open" /\ req' = [req EXCEPT !.state = "answered", !.writer = s]
Idle == UNCHANGED vars
Next == \/ \E s \in Scopes: Open(s)
        \/ \E s \in Scopes: Answer(s)
        \/ Idle
Spec == Init /\ [][Next]_vars
ScopeWrite == req.state = "absent" \/ req.writer = req.owner
====
