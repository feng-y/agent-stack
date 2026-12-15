---- MODULE EventLogScopeBug ----
(* Negative control: the old shared-key shape ignores the writing scope. TLC must find it. *)
EXTENDS Naturals, FiniteSets
CONSTANTS Scopes, Events
VARIABLES rec
vars == <<rec>>
Init == rec = [e \in Events |-> [owner |-> "none", state |-> "absent", writer |-> "none"]]
Submit(s, e) ==
  /\ rec[e].state = "absent"
  /\ rec' = [rec EXCEPT ![e] = [owner |-> s, state |-> "pending", writer |-> s]]
Claim(s, e) ==
  /\ rec[e].state = "pending"
  /\ rec' = [rec EXCEPT ![e] = [rec[e] EXCEPT !.state = "claimed", !.writer = s]]
Ack(s, e) ==
  /\ rec[e].state = "claimed"
  /\ rec' = [rec EXCEPT ![e] = [rec[e] EXCEPT !.state = "done", !.writer = s]]
Idle == UNCHANGED vars
Next == \/ \E s \in Scopes, e \in Events: Submit(s, e)
        \/ \E s \in Scopes, e \in Events: Claim(s, e)
        \/ \E s \in Scopes, e \in Events: Ack(s, e)
        \/ Idle
Spec == Init /\ [][Next]_vars
ScopeWrite == \A e \in Events: rec[e].writer = rec[e].owner
====
