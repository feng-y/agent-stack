--------------------------- MODULE Deferred ---------------------------
(*
  Deferred request / permission contract from src/deferred.ts and DeferredCoordinator.

  Open binds a request to one scope and one immutable operation digest. Only the owner role
  in that scope may answer. Input waits become answered; approval waits become approved or
  denied. Recheck can invalidate on a current permission denial. Consume is legal exactly
  once, only for the approved digest or the answered input message. A denied or invalidated
  request can never be consumed, and a foreign scope can never read or mutate it.
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Scopes, Waits, Roles

States == {"absent", "open", "answered", "approved", "denied", "consumed", "invalidated"}
Kinds == {"input", "approval"}
Digests == {"none", "d1"}

VARIABLES req, effects

vars == <<req, effects>>

Absent == [state |-> "absent", kind |-> "input", opDigest |-> "none", role |-> "owner",
           answerDigest |-> "none", answerCount |-> 0, everApproved |-> FALSE,
           everAnswered |-> FALSE, everDenied |-> FALSE, consumedDigest |-> "none",
           touchedScope |-> "none", reason |-> "none"]

Init ==
  /\ req = [s \in Scopes |-> [q \in Waits |-> Absent]]
  /\ effects = [s \in Scopes |-> [q \in Waits |-> 0]]

TypeOK ==
  /\ req \in [Scopes -> [Waits -> [state : States, kind : Kinds, opDigest : Digests,
       role : Roles, answerDigest : { "none", "a1", "a2" }, answerCount : 0..1,
       everApproved : BOOLEAN, everAnswered : BOOLEAN, everDenied : BOOLEAN,
       consumedDigest : (Digests \cup {"a1", "a2"}), touchedScope : (Scopes \cup {"none"}),
       reason : { "none", "permission_denied", "replaced" }]]]
  /\ effects \in [Scopes -> [Waits -> 0..1]]

Open(s, q, kind) ==
  /\ req[s][q].state = "absent"
  /\ req' = [req EXCEPT ![s][q] =
       [state |-> "open", kind |-> kind,
        opDigest |-> IF kind = "approval" THEN "d1" ELSE "none",
        role |-> "owner", answerDigest |-> "none", answerCount |-> 0,
        everApproved |-> FALSE, everAnswered |-> FALSE, everDenied |-> FALSE,
        consumedDigest |-> "none", touchedScope |-> s, reason |-> "none"]]
  /\ UNCHANGED effects

Answer(s, q, caller, role, digest) ==
  /\ req[s][q].state = "open"
  /\ caller = s
  /\ role = req[s][q].role
  /\ digest \in {"a1", "a2"}
  /\ req' = [req EXCEPT ![s][q] =
       [req[s][q] EXCEPT
         !.state = IF req[s][q].kind = "input" THEN "answered"
                    ELSE IF digest = "a1" THEN "approved" ELSE "denied",
         !.answerDigest = digest, !.answerCount = 1,
         !.everApproved = req[s][q].kind = "approval" /\ digest = "a1",
         !.everAnswered = req[s][q].kind = "input",
         !.everDenied = req[s][q].kind = "approval" /\ digest = "a2",
         !.touchedScope = s]]
  /\ UNCHANGED effects

DuplicateAnswer(s, q, caller, digest) ==
  /\ req[s][q].state \in {"answered", "approved", "denied"}
  /\ caller = s
  /\ digest = req[s][q].answerDigest
  /\ req' = [req EXCEPT ![s][q].touchedScope = s]
  /\ UNCHANGED effects

ConsumeApproval(s, q, caller, digest) ==
  /\ req[s][q].state = "approved"
  /\ caller = s
  /\ digest = req[s][q].opDigest
  /\ req' = [req EXCEPT ![s][q] =
       [req[s][q] EXCEPT !.state = "consumed", !.consumedDigest = digest, !.touchedScope = s]]
  /\ effects' = [effects EXCEPT ![s][q] = effects[s][q] + 1]

ConsumeInput(s, q, caller, digest) ==
  /\ req[s][q].state = "answered"
  /\ caller = s
  /\ digest = req[s][q].answerDigest
  /\ req' = [req EXCEPT ![s][q] =
       [req[s][q] EXCEPT !.state = "consumed", !.consumedDigest = digest, !.touchedScope = s]]
  /\ effects' = [effects EXCEPT ![s][q] = effects[s][q] + 1]

RecheckDeny(s, q, caller) ==
  /\ req[s][q].state \in {"open", "approved", "answered"}
  /\ req[s][q].kind = "approval"
  /\ caller = s
  /\ req' = [req EXCEPT ![s][q] =
       [req[s][q] EXCEPT !.state = "invalidated", !.reason = "permission_denied",
          !.touchedScope = s]]
  /\ UNCHANGED effects

Replace(s, q, caller) ==
  /\ req[s][q].state \in {"open", "answered", "approved"}
  /\ caller = s
  /\ req' = [req EXCEPT ![s][q] =
       [req[s][q] EXCEPT !.state = "invalidated", !.reason = "replaced",
          !.touchedScope = s]]
  /\ UNCHANGED effects

Idle == UNCHANGED vars

Next ==
  \/ \E s \in Scopes, q \in Waits, k \in Kinds: Open(s, q, k)
  \/ \E s \in Scopes, q \in Waits, caller \in Scopes, role \in Roles, d \in {"a1", "a2"}:
       Answer(s, q, caller, role, d)
  \/ \E s \in Scopes, q \in Waits, caller \in Scopes, d \in {"a1", "a2"}:
       DuplicateAnswer(s, q, caller, d)
  \/ \E s \in Scopes, q \in Waits, caller \in Scopes, d \in Digests:
       ConsumeApproval(s, q, caller, d)
  \/ \E s \in Scopes, q \in Waits, caller \in Scopes, d \in {"a1", "a2"}:
       ConsumeInput(s, q, caller, d)
  \/ \E s \in Scopes, q \in Waits, caller \in Scopes: RecheckDeny(s, q, caller)
  \/ \E s \in Scopes, q \in Waits, caller \in Scopes: Replace(s, q, caller)
  \/ Idle

Spec == Init /\ [][Next]_vars

(* Every mutation stayed inside the request's own scope. *)
NoForeignMutation ==
  \A s \in Scopes, q \in Waits:
    req[s][q].touchedScope \in {"none", s}

(* The external operation runs at most once, and only after its matching permit. *)
EffectOnce ==
  \A s \in Scopes, q \in Waits: effects[s][q] <= 1

EffectNeedsPermit ==
  \A s \in Scopes, q \in Waits:
    effects[s][q] = 1 => req[s][q].everApproved \/ req[s][q].everAnswered

ConsumedOnlyAfterPermit ==
  \A s \in Scopes, q \in Waits:
    req[s][q].state = "consumed" =>
      (req[s][q].kind = "approval" => req[s][q].everApproved)
      /\ (req[s][q].kind = "input" => req[s][q].everAnswered)

ConsumedDigestBound ==
  \A s \in Scopes, q \in Waits:
    req[s][q].state = "consumed" =>
      IF req[s][q].kind = "approval"
      THEN req[s][q].consumedDigest = req[s][q].opDigest
      ELSE req[s][q].consumedDigest = req[s][q].answerDigest

DeniedOrInvalidatedNoEffect ==
  \A s \in Scopes, q \in Waits:
    req[s][q].state \in {"denied", "invalidated"} => effects[s][q] = 0

AnswerOnce ==
  \A s \in Scopes, q \in Waits: req[s][q].answerCount <= 1

TerminalStable ==
  \A s \in Scopes, q \in Waits:
    req[s][q].state \in {"consumed", "invalidated", "denied"} =>
      req[s][q].touchedScope /= "none"

=============================================================================
