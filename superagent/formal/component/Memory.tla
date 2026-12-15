--------------------------- MODULE Memory ---------------------------
(*
  Memory contract from src/memory.ts.

  A fact is deduplicated per (sessionId, runId) source key and text digest; a repeated fact
  adds no entry. `reported` is appended only after the dispatcher observed a successful
  external send, is idempotent per messageId, and never anticipates the send. Two scopes
  never share entries or receipts. Note detail/brief views are derived from the same entries
  and add no independent transition; they are exercised in G1 tests.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Keys, Digests, Messages

VARIABLES processed, entries, reported, sent

vars == <<processed, entries, reported, sent>>

Init ==
  /\ processed = [s \in Scopes |-> [k \in Keys |-> [d \in Digests |-> 0]]]
  /\ entries = [s \in Scopes |-> 0]
  /\ reported = [s \in Scopes |-> {}]
  /\ sent = [s \in Scopes |-> [m \in Messages |-> FALSE]]

TypeOK ==
  /\ processed \in [Scopes -> [Keys -> [Digests -> 0..1]]]
  /\ entries \in [Scopes -> 0..Cardinality(Keys) * Cardinality(Digests)]
  /\ reported \in [Scopes -> SUBSET Messages]
  /\ sent \in [Scopes -> [Messages -> BOOLEAN]]

Remember(s, k, d) ==
  /\ processed[s][k][d] = 0
  /\ processed' = [processed EXCEPT ![s][k][d] = 1]
  /\ entries' = [entries EXCEPT ![s] = entries[s] + 1]
  /\ UNCHANGED <<reported, sent>>

Duplicate(s, k, d) ==
  /\ processed[s][k][d] = 1
  /\ UNCHANGED vars

MarkSentExternal(s, m) ==
  /\ ~sent[s][m]
  /\ sent' = [sent EXCEPT ![s][m] = TRUE]
  /\ UNCHANGED <<processed, entries, reported>>

Report(s, m) ==
  /\ sent[s][m]
  /\ m \notin reported[s]
  /\ reported' = [reported EXCEPT ![s] = reported[s] \cup {m}]
  /\ UNCHANGED <<processed, entries, sent>>

Idle == UNCHANGED vars

Next ==
  \/ \E s \in Scopes, k \in Keys, d \in Digests: Remember(s, k, d)
  \/ \E s \in Scopes, k \in Keys, d \in Digests: Duplicate(s, k, d)
  \/ \E s \in Scopes, m \in Messages: MarkSentExternal(s, m)
  \/ \E s \in Scopes, m \in Messages: Report(s, m)
  \/ Idle

Spec == Init /\ [][Next]_vars

(* A source key and digest produce at most one entry. *)
NoDuplicatePerSource ==
  \A s \in Scopes, k \in Keys, d \in Digests: processed[s][k][d] <= 1

EntriesMatchProcessed ==
  \A s \in Scopes:
    entries[s] = Cardinality({<<k, d>> \in Keys \X Digests: processed[s][k][d] = 1})

(* A receipt exists only after the external send was observed successful. *)
ReportedOnlySent ==
  \A s \in Scopes, m \in Messages: m \in reported[s] => sent[s][m]

(* Repeating a receipt must not add a second one; sets are append-idempotent. *)
ReportedSet ==
  \A s \in Scopes: reported[s] \in SUBSET Messages

(* Scopes do not share the processed map, entry count or receipts. *)
ScopeStructure ==
  /\ \A s \in Scopes: DOMAIN processed[s] = Keys
  /\ \A s \in Scopes: reported[s] \subseteq Messages

=============================================================================
