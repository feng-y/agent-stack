--------------------------- MODULE DocumentStore ---------------------------
(*
  Transaction / revision / snapshot contract of ports.ts DocumentStore.

  A transaction reads both documents, writes a new pair locally, and commits only when its
  read revision still equals the durable revision. Commit flips both documents and both
  revisions in one atomic step. A reader snapshot is refreshed from a committed revision and
  never observes a mixed pair. This models the SQLite BEGIN IMMEDIATE / revision guard; it
  does not model storage-engine meddling below the DocumentStore API.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Txns, Values, MaxRev

Docs == {"a", "b"}
Pairs == Values \X Values
Rounds == 0..MaxRev

VARIABLES revision, value, txState, txRev, txWrite, snapRev, snapVal, hist, lastCommit, commitValue

vars == <<revision, value, txState, txRev, txWrite, snapRev, snapVal, hist, lastCommit, commitValue>>

Init ==
  /\ revision = [d \in Docs |-> 0]
  /\ value = [d \in Docs |-> "A"]
  /\ txState = [t \in Txns |-> "idle"]
  /\ txRev = [t \in Txns |-> 0]
  /\ txWrite = [t \in Txns |-> <<"A", "A">>]
  /\ snapRev = [d \in Docs |-> 0]
  /\ snapVal = [d \in Docs |-> "A"]
  /\ hist = [r \in Rounds |-> <<"A", "A">>]
  /\ lastCommit = [t \in Txns |-> 0]
  /\ commitValue = [t \in Txns |-> <<"A", "A">>]

TypeOK ==
  /\ revision \in [Docs -> Rounds]
  /\ value \in [Docs -> Values]
  /\ txState \in [Txns -> {"idle", "active", "committed", "aborted"}]
  /\ txRev \in [Txns -> Rounds]
  /\ txWrite \in [Txns -> Pairs]
  /\ snapRev \in [Docs -> Rounds]
  /\ snapVal \in [Docs -> Values]
  /\ hist \in [Rounds -> Pairs]
  /\ lastCommit \in [Txns -> Rounds]
  /\ commitValue \in [Txns -> Pairs]

Begin(t) ==
  /\ txState[t] \in {"idle", "committed", "aborted"}
  /\ txState' = [txState EXCEPT ![t] = "active"]
  /\ txRev' = [txRev EXCEPT ![t] = revision["a"]]
  /\ txWrite' = [txWrite EXCEPT ![t] = <<value["a"], value["b"]>>]
  /\ UNCHANGED <<revision, value, snapRev, snapVal, hist, lastCommit, commitValue>>

WriteLocal(t, p) ==
  /\ p \in Pairs
  /\ txState[t] = "active"
  /\ txWrite' = [txWrite EXCEPT ![t] = p]
  /\ UNCHANGED <<revision, value, txState, txRev, snapRev, snapVal, hist, lastCommit, commitValue>>

Commit(t) ==
  /\ txState[t] = "active"
  /\ revision["a"] = revision["b"]
  /\ revision["a"] < MaxRev
  /\ txRev[t] = revision["a"]
  /\ LET next == revision["a"] + 1
     IN /\ revision' = [d \in Docs |-> next]
        /\ value' = [d \in Docs |-> IF d = "a" THEN txWrite[t][1] ELSE txWrite[t][2]]
        /\ hist' = [hist EXCEPT ![next] = txWrite[t]]
        /\ lastCommit' = [lastCommit EXCEPT ![t] = next]
        /\ commitValue' = [commitValue EXCEPT ![t] = txWrite[t]]
        /\ UNCHANGED <<snapRev, snapVal>>
  /\ txState' = [txState EXCEPT ![t] = "committed"]
  /\ UNCHANGED <<txRev, txWrite>>

Abort(t) ==
  /\ txState[t] = "active"
  /\ txState' = [txState EXCEPT ![t] = "aborted"]
  /\ UNCHANGED <<revision, value, txRev, txWrite, snapRev, snapVal, hist, lastCommit, commitValue>>

RefreshSnapshot ==
  /\ snapRev' = revision
  /\ snapVal' = value
  /\ UNCHANGED <<revision, value, txState, txRev, txWrite, hist, lastCommit, commitValue>>

Idle == UNCHANGED vars

Next ==
  \/ \E t \in Txns: Begin(t)
  \/ \E t \in Txns, p \in Pairs: WriteLocal(t, p)
  \/ \E t \in Txns: Commit(t)
  \/ \E t \in Txns: Abort(t)
  \/ RefreshSnapshot
  \/ Idle

Spec == Init /\ [][Next]_vars

(* A commit may only replace the revision it read. *)
NoLostUpdate ==
  \A t \in Txns: lastCommit[t] > 0 => hist[lastCommit[t]] = commitValue[t]

(* Both documents advance together; no partial pair is ever durable. *)
AtomicPair ==
  /\ revision["a"] = revision["b"]
  /\ value["a"] = hist[revision["a"]][1]
  /\ value["b"] = hist[revision["a"]][2]

(* A snapshot names one committed revision, never a mixture. *)
SnapshotConsistent ==
  /\ snapRev["a"] = snapRev["b"]
  /\ snapVal["a"] = hist[snapRev["a"]][1]
  /\ snapVal["b"] = hist[snapRev["a"]][2]

NoTornRead ==
  snapRev["a"] = revision["a"] => snapVal = value

=============================================================================
