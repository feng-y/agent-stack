-------------------------- MODULE ChiefEnvironment --------------------------
EXTENDS Naturals, FiniteSets
CONSTANT Bug
Todos == {"a","b"}
Grants == {"ga","gb"}
Execs == {"e1","e2"}
TodoOf(g) == IF g="ga" THEN "a" ELSE "b"
Target(g) == IF g="ga" THEN "x" ELSE "y"
Targets == {"x","y"}
Granted == "v1"
VARIABLES grant, version, generation, revision, action, aGrant, aGen, aRev,
          wrote, seen, health, lock, pc, et, eg, out, basis
vars == <<grant,version,generation,revision,action,aGrant,aGen,aRev,wrote,seen,health,lock,pc,et,eg,out,basis>>
env == <<grant,version,generation,revision>>
book == <<action,aGrant,aGen,aRev,wrote,seen>>
exe == <<lock,pc,et,eg,out,basis>>

Init ==
  /\ grant=[g \in Grants |-> "active"] /\ version=Granted /\ generation=0
  /\ revision=[t \in Todos |-> 0]
  /\ action=[t \in Todos |-> "none"] /\ aGrant=[t \in Todos |-> "-"]
  /\ aGen=[t \in Todos |-> 0] /\ aRev=[t \in Todos |-> 0]
  /\ wrote=[t \in Todos |-> FALSE] /\ seen=[t \in Todos |-> "-"]
  /\ health=[x \in Targets |-> "drift"] /\ lock=[x \in Targets |-> "-"]
  /\ pc=[e \in Execs |-> "idle"] /\ et=[e \in Execs |-> "a"] /\ eg=[e \in Execs |-> "ga"]
  /\ out=[e \in Execs |-> "-"] /\ basis=[e \in Execs |-> TRUE]

\* The scope the Store recheck must establish, evaluated on the real state.
InScope(t,g,gen,rev) ==
  grant[g]="active" /\ TodoOf(g)=t /\ version=Granted /\ gen=generation /\ rev=revision[t]
Release(e) ==
  /\ lock'=[x \in Targets |-> IF lock[x]=e THEN "-" ELSE lock[x]]
  /\ pc'=[pc EXCEPT ![e]="idle"] /\ out'=[out EXCEPT ![e]="-"] /\ basis'=[basis EXCEPT ![e]=TRUE]

Lock(e,t,g) ==
  /\ pc[e]="idle" /\ (Bug="noLock" \/ lock[Target(g)]="-")
  /\ lock'=IF lock[Target(g)]="-" THEN [lock EXCEPT ![Target(g)]=e] ELSE lock
  /\ pc'=[pc EXCEPT ![e]="locked"] /\ et'=[et EXCEPT ![e]=t] /\ eg'=[eg EXCEPT ![e]=g]
  /\ UNCHANGED <<env,book,health,out,basis>>

\* prepare_action + begin_action: one Store recheck, then the in-flight commit.
Begin(e) ==
  LET t==et[e] g==eg[e] IN
  /\ pc[e]="locked" /\ action[t] \in {"none","absent"}
  /\ IF grant[g]="active" /\ version=Granted /\ (Bug="sharedGrant" \/ TodoOf(g)=t)
     THEN /\ action'=[action EXCEPT ![t]="unknown"] /\ aGrant'=[aGrant EXCEPT ![t]=g]
          /\ aGen'=[aGen EXCEPT ![t]=generation] /\ aRev'=[aRev EXCEPT ![t]=revision[t]]
          /\ wrote'=[wrote EXCEPT ![t]=FALSE] /\ seen'=[seen EXCEPT ![t]="-"]
          /\ pc'=[pc EXCEPT ![e]="checked"]
          /\ basis'=[basis EXCEPT ![e]=InScope(t,g,generation,revision[t])]
          /\ UNCHANGED <<lock,out>>
     ELSE Release(e) /\ UNCHANGED book
  /\ UNCHANGED <<env,health,et,eg>>

\* recheck_environment for a requeued attempt of the same unknown action.
Recheck(e) ==
  LET t==et[e] g==eg[e] IN
  /\ pc[e]="locked" /\ action[t] \in {"unknown","confirmed"}
  /\ IF action[t]="unknown" /\ aGrant[t]=g
        /\ (IF Bug="staleRecheck" THEN grant[g]="active" ELSE InScope(t,g,aGen[t],aRev[t]))
     THEN /\ pc'=[pc EXCEPT ![e]="checked"] /\ out'=[out EXCEPT ![e]="retry"]
          /\ basis'=[basis EXCEPT ![e]=InScope(t,g,aGen[t],aRev[t])]
          /\ UNCHANGED lock
     ELSE Release(e)
  /\ UNCHANGED <<env,book,health,et,eg>>

\* The installer refuses in preflight and writes nothing. On a retry an earlier attempt may have written.
Refuse(e) ==
  /\ pc[e]="checked" /\ pc'=[pc EXCEPT ![e]="result"]
  /\ out'=[out EXCEPT ![e]=IF @="retry" THEN "refusedRetry" ELSE "refused"]
  /\ UNCHANGED <<env,book,health,lock,et,eg,basis>>
Start(e) ==
  /\ pc[e]="checked" /\ pc'=[pc EXCEPT ![e]="installing"]
  /\ UNCHANGED <<env,book,health,lock,et,eg,out,basis>>
Finish(e) ==
  LET t==et[e] x==Target(eg[e]) IN
  /\ pc[e]="installing"
  /\ \/ health'=[health EXCEPT ![x]=version] /\ out'=[out EXCEPT ![e]="applied"]
     \/ health'=[health EXCEPT ![x]="partial"] /\ out'=[out EXCEPT ![e]="partial"]
     \/ health' \in {health, [health EXCEPT ![x]="partial"], [health EXCEPT ![x]=version]}
        /\ out'=[out EXCEPT ![e]="timeout"]
  /\ wrote'=[wrote EXCEPT ![t]=TRUE] /\ pc'=[pc EXCEPT ![e]="result"]
  /\ UNCHANGED <<env,action,aGrant,aGen,aRev,seen,lock,et,eg,basis>>

\* action_result: only an unknown row takes a result.
Result(e) ==
  LET t==et[e] x==Target(eg[e]) IN
  /\ pc[e]="result"
  /\ IF action[t]="unknown" \/ Bug="staleSubmit"
     THEN CASE out[e]="refused" \/ (Bug="absentTimeout" /\ out[e]="timeout") ->
                 action'=[action EXCEPT ![t]="absent"] /\ UNCHANGED seen
            [] out[e]="applied" /\ health[x]=Granted ->
                 action'=[action EXCEPT ![t]="confirmed"] /\ seen'=[seen EXCEPT ![t]=health[x]]
            [] OTHER -> UNCHANGED <<action,seen>>
     ELSE UNCHANGED <<action,seen>>
  /\ Release(e)
  /\ UNCHANGED <<env,aGrant,aGen,aRev,wrote,health,et,eg>>

Crash(e) ==
  LET x==Target(eg[e]) IN
  /\ pc[e] \in {"locked","checked","installing","result"}
  /\ IF pc[e]="installing"
     THEN /\ health' \in {health, [health EXCEPT ![x]="partial"], [health EXCEPT ![x]=version]}
          /\ wrote'=[wrote EXCEPT ![et[e]]=TRUE]
     ELSE UNCHANGED <<health,wrote>>
  /\ Release(e)
  /\ UNCHANGED <<env,action,aGrant,aGen,aRev,seen,et,eg>>

\* repair_status reads doctor without the lock and settles only the granted version.
Status(t) ==
  /\ action[t]="unknown"
  /\ LET h==health[Target(aGrant[t])] IN
     /\ IF Bug="statusAnyVersion" THEN h \in {"v1","v2"} ELSE h=Granted
     /\ action'=[action EXCEPT ![t]="confirmed"] /\ seen'=[seen EXCEPT ![t]=h]
  /\ UNCHANGED <<env,aGrant,aGen,aRev,wrote,health,exe>>

Revoke(g) == grant[g]="active" /\ grant'=[grant EXCEPT ![g]="revoked"]
             /\ UNCHANGED <<version,generation,revision,book,health,exe>>
Upgrade == version="v1" /\ version'="v2" /\ UNCHANGED <<grant,generation,revision,book,health,exe>>
Replace == generation=0 /\ generation'=1 /\ UNCHANGED <<grant,version,revision,book,health,exe>>
Revise(t) == revision[t]=0 /\ revision'=[revision EXCEPT ![t]=1]
             /\ UNCHANGED <<grant,version,generation,book,health,exe>>
Drift(x) == health[x]#"drift" /\ health'=[health EXCEPT ![x]="drift"] /\ UNCHANGED <<env,book,exe>>
PersonInstall(x) == health[x]#version /\ health'=[health EXCEPT ![x]=version] /\ UNCHANGED <<env,book,exe>>

Next ==
  \/ \E e \in Execs: Begin(e) \/ Recheck(e) \/ Refuse(e) \/ Start(e) \/ Finish(e) \/ Result(e) \/ Crash(e)
                    \/ \E t \in Todos, g \in Grants: Lock(e,t,g)
  \/ \E t \in Todos: Status(t) \/ Revise(t)
  \/ \E g \in Grants: Revoke(g)
  \/ \E x \in Targets: Drift(x) \/ PersonInstall(x)
  \/ Upgrade \/ Replace
Spec == Init /\ [][Next]_vars

TypeOK ==
  /\ grant \in [Grants -> {"active","revoked"}] /\ version \in {"v1","v2"} /\ generation \in 0..1
  /\ revision \in [Todos -> 0..1]
  /\ action \in [Todos -> {"none","unknown","confirmed","absent"}]
  /\ aGrant \in [Todos -> Grants \cup {"-"}] /\ aGen \in [Todos -> 0..1] /\ aRev \in [Todos -> 0..1]
  /\ wrote \in [Todos -> BOOLEAN] /\ seen \in [Todos -> {"-","drift","partial","v1","v2"}]
  /\ health \in [Targets -> {"drift","partial","v1","v2"}] /\ lock \in [Targets -> Execs \cup {"-"}]
  /\ pc \in [Execs -> {"idle","locked","checked","installing","result"}]
  /\ out \in [Execs -> {"-","retry","refused","refusedRetry","applied","partial","timeout"}] /\ basis \in [Execs -> BOOLEAN]
\* An install starts only when its Todo, grant, version, generation and revision held at the recheck.
InstallScoped == \A e \in Execs: pc[e] \in {"checked","installing"} => basis[e]
OneInstaller == \A x \in Targets: Cardinality({e \in Execs: pc[e]="installing" /\ Target(eg[e])=x}) <= 1
NoFalseAbsent == \A t \in Todos: action[t]="absent" => ~wrote[t]
NoFalseReceipt == \A t \in Todos: action[t]="confirmed" => seen[t]=Granted
ConfirmedStays == [][\A t \in Todos: action[t]="confirmed" => action'[t]="confirmed"]_vars
=============================================================================
