--------------------------- MODULE NativeDecision ---------------------------
(*
  Delivery of a person's answer to a native prompt: DeferredRequests.claimDecision, SuperAgent.answer
  with a delivery, EffectDispatcher's wait step and nativeDecisionExecutor. An approval takes approve
  or deny; a question takes one structured answer.

  The answer and its delivery Effect commit together, and the Effect carries that answer. A wait
  answers once. The dispatcher claims the Effect, then spends the wait (an approval or an answered
  question becomes consumed, a denial stays denied) immediately before the key; a revoked or changed
  wait settles the Effect denied. The native port either proves a refusal before any key or submits
  the key; the Effect confirms only when the runtime recorded the outcome the decision implies, or
  exactly the answer sent. A live pre-key deferral returns a freshly spent wait to its original
  decision with the pending Effect. A non-idempotent delivery recovered with a consumed wait or
  earlier uncertainty must reconcile evidence without another key.
*)
EXTENDS Naturals

CONSTANTS Approvals, Questions, Answers, Bug
ASSUME Bug \in {"none", "noClaim", "resendUnknown", "confirmUnproven", "reanswer", "absentOnUnproven", "keepSpent"}
ASSUME Approvals \cap Questions = {}

Reqs == Approvals \cup Questions

VARIABLES wait, eff, dec, ans, stage, keys, badKey, replaced, recorded, recovery

vars == <<wait, eff, dec, ans, stage, keys, badKey, replaced, recorded, recovery>>

Init ==
  /\ wait = [r \in Reqs |-> "open"]
  /\ eff = [r \in Reqs |-> "none"]
  /\ dec = [r \in Reqs |-> "none"]
  /\ ans = [r \in Reqs |-> "none"]
  /\ stage = [r \in Reqs |-> "idle"]
  /\ keys = [r \in Reqs |-> 0]
  /\ badKey = FALSE
  /\ replaced = [r \in Reqs |-> FALSE]
  /\ recorded = [r \in Reqs |-> "none"]
  /\ recovery = [r \in Reqs |-> "none"]

TypeOK ==
  /\ wait \in [Reqs -> {"open", "approved", "denied", "answered", "consumed", "invalidated"}]
  /\ eff \in [Reqs -> {"none", "pending", "claimed", "confirmed", "failed", "denied", "unknown"}]
  /\ dec \in [Reqs -> {"none", "approve", "deny"} \cup Answers]
  /\ ans \in [Reqs -> {"none"} \cup Answers]
  /\ stage \in [Reqs -> {"idle", "spent", "superseded", "permitted", "keyed"}]
  /\ keys \in [Reqs -> 0..3]
  /\ recorded \in [Reqs -> {"none", "matched", "other"}]
  /\ recovery \in [Reqs -> {"none", "consumed", "uncertain"}]

Decide(r, d) ==
  /\ r \in Approvals
  /\ wait[r] = "open"
  /\ wait' = [wait EXCEPT ![r] = IF d = "approve" THEN "approved" ELSE "denied"]
  /\ eff' = [eff EXCEPT ![r] = "pending"]
  /\ dec' = [dec EXCEPT ![r] = d]
  /\ UNCHANGED <<ans, stage, keys, badKey, replaced, recorded>>

Answer(r, a) ==
  /\ r \in Questions
  /\ wait[r] = "open"
  /\ wait' = [wait EXCEPT ![r] = "answered"]
  /\ eff' = [eff EXCEPT ![r] = "pending"]
  /\ dec' = [dec EXCEPT ![r] = a]
  /\ ans' = [ans EXCEPT ![r] = a]
  /\ UNCHANGED <<stage, keys, badKey, replaced, recorded>>

Reanswer(r, a) ==
  /\ Bug = "reanswer"
  /\ r \in Questions /\ wait[r] = "answered" /\ ans[r] # a
  /\ ans' = [ans EXCEPT ![r] = a]
  /\ UNCHANGED <<wait, eff, dec, stage, keys, badKey, replaced, recorded>>

Revoke(r) ==
  /\ wait[r] \in {"open", "approved", "answered"}
  /\ wait' = [wait EXCEPT ![r] = "invalidated"]
  /\ UNCHANGED <<eff, dec, ans, stage, keys, badKey, replaced, recorded>>

Replace(r) ==
  /\ ~replaced[r]
  /\ replaced' = [replaced EXCEPT ![r] = TRUE]
  /\ UNCHANGED <<wait, eff, dec, ans, stage, keys, badKey, recorded>>

Claim(r) ==
  /\ eff[r] = "pending"
  /\ eff' = [eff EXCEPT ![r] = "claimed"]
  /\ stage' = [stage EXCEPT ![r] = "idle"]
  /\ UNCHANGED <<wait, dec, ans, keys, badKey, replaced, recorded>>

Permits(r) ==
  \/ dec[r] = "approve" /\ wait[r] \in {"approved", "consumed"}
  \/ dec[r] = "deny" /\ wait[r] = "denied"
  \/ dec[r] \in Answers /\ wait[r] \in {"answered", "consumed"}

Spends(r) ==
  \/ dec[r] = "approve" /\ wait[r] = "approved"
  \/ dec[r] \in Answers /\ wait[r] = "answered"

\* Load a persisted pending Effect. keys counts submissions by the recovering dispatcher.
RecoverPending(r) ==
  /\ eff[r] = "pending" /\ recovery[r] = "none" /\ Spends(r)
  /\ \E s \in {"consumed", "uncertain"}:
       /\ recovery' = [recovery EXCEPT ![r] = s]
       /\ wait' = [wait EXCEPT ![r] = IF s = "consumed" THEN "consumed" ELSE @]
  /\ \E o \in {"none", "matched"}: recorded' = [recorded EXCEPT ![r] = o]
  /\ UNCHANGED <<eff, dec, ans, stage, keys, badKey, replaced>>

ClaimDecision(r) ==
  /\ eff[r] = "claimed" /\ stage[r] = "idle"
  /\ IF (wait[r] = "consumed" \/ recovery[r] = "uncertain") /\ Bug # "noClaim"
     THEN /\ eff' = [eff EXCEPT ![r] = "unknown"]
          /\ UNCHANGED <<wait, stage>>
     ELSE IF Permits(r) \/ Bug = "noClaim"
     THEN /\ wait' = [wait EXCEPT ![r] = IF Spends(r) THEN "consumed" ELSE @]
          /\ stage' = [stage EXCEPT ![r] = IF Spends(r) THEN "spent" ELSE "permitted"]
          /\ UNCHANGED eff
     ELSE /\ eff' = [eff EXCEPT ![r] = "denied"]
          /\ UNCHANGED <<wait, stage>>
  /\ UNCHANGED <<dec, ans, keys, badKey, replaced, recorded>>

Faithful(r) ==
  \/ dec[r] = "approve" /\ wait[r] = "consumed"
  \/ dec[r] = "deny" /\ wait[r] = "denied"
  \/ dec[r] \in Answers /\ wait[r] = "consumed" /\ dec[r] = ans[r]

\* Another admission of the consumed wait advances its revision before this executor settles.
SupersedeSpend(r) ==
  /\ eff[r] = "claimed" /\ stage[r] = "spent"
  /\ stage' = [stage EXCEPT ![r] = "superseded"]
  /\ UNCHANGED <<wait, eff, dec, ans, keys, badKey, replaced, recorded>>

Key(r) ==
  /\ eff[r] = "claimed" /\ stage[r] \in {"spent", "superseded", "permitted"}
  /\ IF replaced[r]
     THEN /\ eff' = [eff EXCEPT ![r] = "failed"]
          /\ UNCHANGED <<stage, keys, badKey, recorded>>
     ELSE /\ stage' = [stage EXCEPT ![r] = "keyed"]
          /\ keys' = [keys EXCEPT ![r] = @ + 1]
          /\ badKey' = (badKey \/ ~Faithful(r))
          /\ \E o \in {"matched", "other"}: recorded' = [recorded EXCEPT ![r] = o]
          /\ UNCHANGED eff
  /\ UNCHANGED <<wait, dec, ans, replaced>>

Receipt(r) ==
  /\ eff[r] = "claimed" /\ stage[r] = "keyed"
  /\ eff' = [eff EXCEPT ![r] =
       IF recorded[r] = "matched" \/ Bug = "confirmUnproven" THEN "confirmed"
       ELSE IF Bug = "absentOnUnproven" THEN "failed" ELSE "unknown"]
  /\ UNCHANGED <<wait, dec, ans, stage, keys, badKey, replaced, recorded>>

DecidedState(r) == CASE dec[r] = "approve" -> "approved"
                     [] dec[r] = "deny" -> "denied"
                     [] OTHER -> "answered"

Defer(r) ==
  /\ eff[r] = "claimed" /\ stage[r] \in {"idle", "spent", "superseded", "permitted"}
  /\ recovery[r] # "uncertain"
  /\ eff' = [eff EXCEPT ![r] = IF stage[r] = "superseded" THEN "unknown" ELSE "pending"]
  /\ wait' = [wait EXCEPT ![r] = IF stage[r] = "spent" /\ Bug # "keepSpent" THEN DecidedState(r) ELSE @]
  /\ stage' = [stage EXCEPT ![r] = IF @ = "superseded" THEN @ ELSE "idle"]
  /\ UNCHANGED <<dec, ans, keys, badKey, replaced, recorded>>

LoseClaim(r) ==
  /\ eff[r] = "claimed"
  /\ eff' = [eff EXCEPT ![r] = "unknown"]
  /\ UNCHANGED <<wait, dec, ans, stage, keys, badKey, replaced, recorded>>

Settle(r) ==
  /\ eff[r] = "unknown"
  /\ IF Bug = "resendUnknown"
     THEN eff' = [eff EXCEPT ![r] = "pending"]
     ELSE /\ recorded[r] = "matched"
          /\ eff' = [eff EXCEPT ![r] = "confirmed"]
  /\ UNCHANGED <<wait, dec, ans, stage, keys, badKey, replaced, recorded>>

Next ==
  \E r \in Reqs:
    \/ RecoverPending(r)
    \/ /\ UNCHANGED recovery
       /\ \/ \E d \in {"approve", "deny"}: Decide(r, d)
          \/ \E a \in Answers: Answer(r, a) \/ Reanswer(r, a)
          \/ Revoke(r) \/ Replace(r) \/ Claim(r) \/ ClaimDecision(r) \/ SupersedeSpend(r)
          \/ Defer(r) \/ Key(r) \/ Receipt(r) \/ LoseClaim(r) \/ Settle(r)

Spec == Init /\ [][Next]_vars

PendingDecision == \A r \in Reqs: eff[r] = "pending" /\ recovery[r] # "consumed" => wait[r] \in {DecidedState(r), "invalidated"}

RecoveryNeedsEvidence == \A r \in Reqs: recovery[r] # "none" =>
  /\ keys[r] = 0 /\ eff[r] \notin {"denied", "failed"}
  /\ recovery[r] = "consumed" => wait[r] = "consumed"

SpentUntilDeferred == \A r \in Reqs: stage[r] \in {"spent", "superseded", "keyed"} /\ dec[r] # "deny" => wait[r] = "consumed"

KeyMatchesDecision == ~badKey

OneKey == \A r \in Reqs: keys[r] <= 1

NoFalseConfirm == \A r \in Reqs: eff[r] = "confirmed" => recorded[r] = "matched"

RefusedOrDeniedNoKey == \A r \in Reqs: eff[r] \in {"failed", "denied"} => keys[r] = 0

RevokedNoKey == \A r \in Reqs: wait[r] = "invalidated" => keys[r] = 0
=============================================================================
