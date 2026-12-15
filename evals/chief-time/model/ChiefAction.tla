-------------------------- MODULE ChiefAction --------------------------
EXTENDS Naturals
CONSTANT Todos
VARIABLES generation, mode, revision, automatic, action, aGen, aRev, effects, proof, completed
vars == <<generation,mode,revision,automatic,action,aGen,aRev,effects,proof,completed>>
Init ==
  /\ generation=0 /\ mode="auto"
  /\ revision=[t \in Todos |-> 0] /\ automatic=[t \in Todos |-> TRUE]
  /\ action=[t \in Todos |-> "none"] /\ aGen=[t \in Todos |-> 0]
  /\ aRev=[t \in Todos |-> 0] /\ effects=[t \in Todos |-> 0]
  /\ proof=[t \in Todos |-> FALSE] /\ completed=[t \in Todos |-> FALSE]
Prepare(t,g,r) ==
  /\ mode="auto" /\ automatic[t] /\ ~completed[t]
  /\ g=generation /\ r=revision[t]
  /\ action[t] \in {"none","absent"}
  /\ action'=[action EXCEPT ![t]="prepared"]
  /\ aGen'=[aGen EXCEPT ![t]=g] /\ aRev'=[aRev EXCEPT ![t]=r]
  /\ UNCHANGED <<generation,mode,revision,automatic,effects,proof,completed>>
Invoke(t,g,r) ==
  /\ mode="auto" /\ automatic[t] /\ ~completed[t]
  /\ g=generation /\ r=revision[t] /\ g=aGen[t] /\ r=aRev[t]
  /\ action[t]="prepared"
  /\ action'=[action EXCEPT ![t]="unknown"]
  /\ effects' \in {[effects EXCEPT ![t]=@], [effects EXCEPT ![t]=@+1]}
  /\ UNCHANGED <<generation,mode,revision,automatic,aGen,aRev,proof,completed>>
Confirm(t) ==
  /\ action[t]="unknown" /\ effects[t]=1
  /\ action'=[action EXCEPT ![t]="confirmed"]
  /\ UNCHANGED <<generation,mode,revision,automatic,aGen,aRev,effects,proof,completed>>
Absent(t) ==
  /\ action[t]="unknown" /\ effects[t]=0
  /\ action'=[action EXCEPT ![t]="absent"]
  /\ UNCHANGED <<generation,mode,revision,automatic,aGen,aRev,effects,proof,completed>>
PauseTodo(t) ==
  /\ automatic[t]
  /\ automatic'=[automatic EXCEPT ![t]=FALSE]
  /\ action'=[action EXCEPT ![t]=IF @="prepared" THEN "cancelled" ELSE @]
  /\ UNCHANGED <<generation,mode,revision,aGen,aRev,effects,proof,completed>>
ResumeTodo(t) ==
  /\ ~automatic[t]
  /\ automatic'=[automatic EXCEPT ![t]=TRUE]
  /\ UNCHANGED <<generation,mode,revision,action,aGen,aRev,effects,proof,completed>>
Revise(t) ==
  /\ revision[t]=0
  /\ revision'=[revision EXCEPT ![t]=1]
  /\ action'=[action EXCEPT ![t]=IF @="prepared" THEN "cancelled" ELSE @]
  /\ UNCHANGED <<generation,mode,automatic,aGen,aRev,effects,proof,completed>>
PauseAll ==
  /\ mode="auto" /\ mode'="manual"
  /\ action'=[t \in Todos |-> IF action[t]="prepared" THEN "cancelled" ELSE action[t]]
  /\ UNCHANGED <<generation,revision,automatic,aGen,aRev,effects,proof,completed>>
ResumeAll ==
  /\ mode="manual" /\ mode'="auto"
  /\ UNCHANGED <<generation,revision,automatic,action,aGen,aRev,effects,proof,completed>>
Replace ==
  /\ mode="manual" /\ generation=0
  /\ \A t \in Todos: action[t]#"unknown"
  /\ generation'=1 /\ mode'="auto"
  /\ action'=[t \in Todos |-> IF action[t]="prepared" THEN "cancelled" ELSE action[t]]
  /\ UNCHANGED <<revision,automatic,aGen,aRev,effects,proof,completed>>
GetProof(t) ==
  /\ ~proof[t] /\ proof'=[proof EXCEPT ![t]=TRUE]
  /\ UNCHANGED <<generation,mode,revision,automatic,action,aGen,aRev,effects,completed>>
Complete(t) ==
  /\ ~completed[t] /\ proof[t] /\ action[t]#"unknown"
  /\ completed'=[completed EXCEPT ![t]=TRUE]
  /\ action'=[action EXCEPT ![t]=IF @="prepared" THEN "cancelled" ELSE @]
  /\ UNCHANGED <<generation,mode,revision,automatic,aGen,aRev,effects,proof>>
Next == PauseAll \/ ResumeAll \/ Replace
        \/ (\E t \in Todos: Confirm(t) \/ Absent(t) \/ PauseTodo(t) \/ ResumeTodo(t)
             \/ Revise(t) \/ GetProof(t) \/ Complete(t)
             \/ (\E g \in 0..1, r \in 0..1: Prepare(t,g,r) \/ Invoke(t,g,r)))
Spec == Init /\ [][Next]_vars
TypeOK == /\ generation \in 0..1 /\ mode \in {"auto","manual"}
          /\ revision \in [Todos -> 0..1] /\ automatic \in [Todos -> BOOLEAN]
          /\ action \in [Todos -> {"none","prepared","unknown","confirmed","absent","cancelled"}]
          /\ aGen \in [Todos -> 0..1] /\ aRev \in [Todos -> 0..1]
          /\ effects \in [Todos -> Nat] /\ proof \in [Todos -> BOOLEAN] /\ completed \in [Todos -> BOOLEAN]
NoDuplicate == \A t \in Todos: effects[t]<=1
NoFalseReceipt == \A t \in Todos: action[t]="confirmed" => effects[t]=1
NoForgottenEffect == \A t \in Todos: effects[t]>0 => action[t] \in {"unknown","confirmed"}
PreparedIsAuthorized == \A t \in Todos: action[t]="prepared" =>
    mode="auto" /\ automatic[t] /\ ~completed[t] /\ aGen[t]=generation /\ aRev[t]=revision[t]
CompleteHasProof == \A t \in Todos: completed[t] => proof[t] /\ action[t]#"unknown"
StaleOwnerBlocked == generation=1 => \A t \in Todos: \A r \in 0..1: ~(ENABLED Invoke(t,0,r))
Independent == \A t \in Todos: (mode="auto" /\ automatic[t] /\ ~completed[t]
   /\ action[t] \in {"none","absent"}) => ENABLED Prepare(t,generation,revision[t])
=============================================================================
