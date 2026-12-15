---- MODULE RunDouble ----
(* Negative control: admit without the one-active-run guard. *)
EXTENDS Naturals, FiniteSets
CONSTANTS Runs
VARIABLES active
vars == <<active>>
Init == active = {}
Admit(r) == /\ r \notin active /\ active' = active \cup {r}
Release(r) == /\ r \in active /\ active' = active \ {r}
Idle == UNCHANGED vars
Next == \/ \E r \in Runs: Admit(r)
        \/ \E r \in Runs: Release(r)
        \/ Idle
Spec == Init /\ [][Next]_vars
OneActiveRun == Cardinality(active) <= 1
====
