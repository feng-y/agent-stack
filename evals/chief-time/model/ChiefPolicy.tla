---------------------------- MODULE ChiefPolicy ----------------------------
EXTENDS Naturals
CONSTANT Bug
ASSUME Bug \in {"none","crossScope","wideMatcher","noPolicyRecheck","rederive","absentOnUnknown"}
Todos == {"a","b"}
Execs == {"a1","a2","b1"}
T(e) == IF e="b1" THEN "b" ELSE "a"
Reqs == {"r1","r2"}
Id(n) == IF n=1 THEN "r1" ELSE "r2"
VARIABLES req, used, policy, target, grant, derived, revokedFor, row, pc, seen, keys, okBegin
vars == <<req,used,policy,target,grant,derived,revokedFor,row,pc,seen,keys,okBegin>>
world == <<req,used,policy,target,grant,derived,revokedFor,row,keys>>
exec == <<pc,seen,okBegin>>

Covered(t,r) == t="a" /\ r="r1"
Matcher(t,r) == (t="a" \/ Bug="crossScope") /\ (r="r1" \/ Bug="wideMatcher")
Holds(t,r) == policy="active" /\ target="same" /\ Matcher(t,r)
Truly(t,r) == policy="active" /\ target="same" /\ Covered(t,r)

Init ==
  /\ req=[t \in Todos |-> "none"] /\ used=[t \in Todos |-> 0] /\ policy="none" /\ target="same"
  /\ grant=[t \in Todos |-> "none"] /\ derived=[t \in Todos |-> {}] /\ revokedFor=[t \in Todos |-> {}]
  /\ row=[t \in Todos |-> "none"] /\ pc=[e \in Execs |-> "idle"] /\ seen=[e \in Execs |-> "none"]
  /\ keys=[t \in Todos |-> [r \in Reqs |-> 0]] /\ okBegin=[e \in Execs |-> FALSE]

NewRequest(t) == used[t]<2 /\ req'=[req EXCEPT ![t]=Id(used[t]+1)] /\ used'=[used EXCEPT ![t]=@+1]
                 /\ UNCHANGED <<policy,target,grant,derived,revokedFor,row,keys>> /\ UNCHANGED exec
PersonAnswers(t) == req[t]#"none" /\ req'=[req EXCEPT ![t]="none"]
                    /\ UNCHANGED <<used,policy,target,grant,derived,revokedFor,row,keys>> /\ UNCHANGED exec
CreatePolicy == policy="none" /\ policy'="active" /\ UNCHANGED <<req,used,target,grant,derived,revokedFor,row,keys>> /\ UNCHANGED exec
RevokePolicy == policy="active" /\ policy'="revoked" /\ UNCHANGED <<req,used,target,grant,derived,revokedFor,row,keys>> /\ UNCHANGED exec
TargetChange == target="same" /\ target'="changed" /\ UNCHANGED <<req,used,policy,grant,derived,revokedFor,row,keys>> /\ UNCHANGED exec
RevokeGrant(t) == grant[t]#"none" /\ grant'=[grant EXCEPT ![t]="none"] /\ revokedFor'=[revokedFor EXCEPT ![t]=@ \cup {grant[t]}]
                  /\ UNCHANGED <<req,used,policy,target,derived,row,keys>> /\ UNCHANGED exec

Derive(t) ==
  /\ req[t]#"none" /\ grant[t]="none" /\ Holds(t,req[t]) /\ (Bug="rederive" \/ req[t] \notin derived[t])
  /\ grant'=[grant EXCEPT ![t]=req[t]] /\ derived'=[derived EXCEPT ![t]=@ \cup {req[t]}]
  /\ UNCHANGED <<req,used,policy,target,revokedFor,row,keys>> /\ UNCHANGED exec

Check(e) ==
  /\ pc[e]="idle" /\ grant[T(e)]#"none" /\ req[T(e)]=grant[T(e)]
  /\ pc'=[pc EXCEPT ![e]="checked"] /\ seen'=[seen EXCEPT ![e]=grant[T(e)]]
  /\ UNCHANGED world /\ UNCHANGED okBegin
Begin(e) ==
  LET t==T(e) IN
  /\ pc[e]="checked"
  /\ IF row[t]="none" /\ grant[t]=seen[e] /\ (Bug="noPolicyRecheck" \/ (Holds(t,seen[e]) /\ req[t]=seen[e]))
     THEN /\ row'=[row EXCEPT ![t]="unknown"] /\ pc'=[pc EXCEPT ![e]="begun"]
          /\ okBegin'=[okBegin EXCEPT ![e]=Truly(t,seen[e]) /\ req[t]=seen[e] /\ seen[e] \notin revokedFor[t]]
     ELSE /\ pc'=[pc EXCEPT ![e]="idle"] /\ UNCHANGED <<row,okBegin>>
  /\ UNCHANGED <<req,used,policy,target,grant,derived,revokedFor,seen,keys>>
Key(e) ==
  LET t==T(e) r==seen[e] IN
  /\ pc[e]="begun"
  /\ IF req[t]#r
     THEN row'=[row EXCEPT ![t]="none"] /\ pc'=[pc EXCEPT ![e]="done"] /\ UNCHANGED keys
     ELSE keys'=[keys EXCEPT ![t][r]=@+1] /\ pc'=[pc EXCEPT ![e]="keyed"] /\ UNCHANGED row
  /\ UNCHANGED <<req,used,policy,target,grant,derived,revokedFor,seen,okBegin>>
Finish(e) ==
  LET t==T(e) IN
  /\ pc[e]="keyed" /\ pc'=[pc EXCEPT ![e]="done"]
  /\ \/ /\ req'=[req EXCEPT ![t]="none"] /\ row'=[row EXCEPT ![t]="none"] /\ grant'=[grant EXCEPT ![t]="none"]
     \/ /\ \E delivered \in BOOLEAN: req'=[req EXCEPT ![t]=IF delivered THEN "none" ELSE @]
        /\ row'=[row EXCEPT ![t]=IF Bug="absentOnUnknown" THEN "none" ELSE "unknown"] /\ UNCHANGED grant
  /\ UNCHANGED <<used,policy,target,derived,revokedFor,seen,keys,okBegin>>
Crash(e) == pc[e] \in {"checked","begun","keyed"} /\ pc'=[pc EXCEPT ![e]="idle"] /\ UNCHANGED world /\ UNCHANGED <<seen,okBegin>>

Next == \/ CreatePolicy \/ RevokePolicy \/ TargetChange
        \/ \E t \in Todos: NewRequest(t) \/ PersonAnswers(t) \/ RevokeGrant(t) \/ Derive(t)
        \/ \E e \in Execs: Check(e) \/ Begin(e) \/ Key(e) \/ Finish(e) \/ Crash(e)
Spec == Init /\ [][Next]_vars

TypeOK == /\ req \in [Todos -> Reqs \cup {"none"}] /\ grant \in [Todos -> Reqs \cup {"none"}]
          /\ row \in [Todos -> {"none","unknown"}] /\ policy \in {"none","active","revoked"}
          /\ pc \in [Execs -> {"idle","checked","begun","keyed","done"}]
KeyUnderPolicy == \A e \in Execs: pc[e]="keyed" => okBegin[e]
OneKey == \A t \in Todos, r \in Reqs: keys[t][r] <= 1
=============================================================================
