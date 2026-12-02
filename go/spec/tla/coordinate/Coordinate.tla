---- MODULE Coordinate ----
\* Agent A holds a file intent for its task. Agent B's harness is about to edit the same file.
\* B's pre-edit hook sees A's intent, and the two agents settle it with no human in the loop,
\* unless the conflict ladder runs out. Pareto is an option that this release leaves off.
EXTENDS Naturals
CONSTANTS ParetoEnabled, MaxRounds
VARIABLES phase, overlap, rounds, bEdits, humansAsked, decider, resolutions
vars == <<phase, overlap, rounds, bEdits, humansAsked, decider, resolutions>>
Settled == {"proceed apart", "proceed with shared shape", "owner's call stands",
            "debate agreed", "pareto picked", "owners decided"}

Init == /\ phase = "A holds the file" /\ overlap = "unknown" /\ rounds = 0
        /\ bEdits = FALSE /\ humansAsked = FALSE /\ decider = "none" /\ resolutions = 0

Settle(p) == /\ phase' = p /\ resolutions' = resolutions + 1

BHookSeesIntent == /\ phase = "A holds the file"
    /\ \E o \in {"other region", "same region, compatible", "same region, conflicting"} :
         /\ overlap' = o
         /\ phase' = IF o = "other region" THEN "exchange notes" ELSE "talk about the change"
    /\ UNCHANGED <<rounds, bEdits, humansAsked, decider, resolutions>>

NotesExchanged == /\ phase = "exchange notes"
    /\ Settle("proceed apart")
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, decider>>

AgentsAgreeAShape == /\ phase = "talk about the change" /\ overlap = "same region, compatible"
    /\ Settle("proceed with shared shape")
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, decider>>

AgentsFindAConflict == /\ phase = "talk about the change" /\ overlap = "same region, conflicting"
    /\ phase' = "task owner decides" /\ decider' = "A"
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, resolutions>>

OtherAgentAccepts == /\ phase = "task owner decides"
    /\ Settle("owner's call stands")
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, decider>>

OtherAgentContests == /\ phase = "task owner decides"
    /\ phase' = "debate" /\ decider' = "both"
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, resolutions>>

DebateRound == /\ phase = "debate" /\ rounds < MaxRounds
    /\ rounds' = rounds + 1
    /\ UNCHANGED <<phase, overlap, bEdits, humansAsked, decider, resolutions>>

DebateAgrees == /\ phase = "debate"
    /\ Settle("debate agreed")
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, decider>>

DebateDeadlocks == /\ phase = "debate" /\ rounds = MaxRounds
    /\ (IF ParetoEnabled
          THEN phase' = "pareto" /\ decider' = "judge" /\ UNCHANGED humansAsked
          ELSE phase' = "owners asked" /\ decider' = "owners" /\ humansAsked' = TRUE)
    /\ UNCHANGED <<overlap, rounds, bEdits, resolutions>>

JudgePicks == /\ phase = "pareto"
    /\ Settle("pareto picked")
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, decider>>

OwnersDecide == /\ phase = "owners asked"
    /\ Settle("owners decided")
    /\ UNCHANGED <<overlap, rounds, bEdits, humansAsked, decider>>

BEdits == /\ phase \in Settled /\ ~bEdits
    /\ bEdits' = TRUE
    /\ UNCHANGED <<phase, overlap, rounds, humansAsked, decider, resolutions>>

Done == /\ bEdits /\ UNCHANGED vars

Next == \/ BHookSeesIntent \/ NotesExchanged \/ AgentsAgreeAShape \/ AgentsFindAConflict
        \/ OtherAgentAccepts \/ OtherAgentContests \/ DebateRound \/ DebateAgrees
        \/ DebateDeadlocks \/ JudgePicks \/ OwnersDecide \/ BEdits \/ Done
Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

\* Rules the reader agreed to.
NoEditBeforeSettled == bEdits => phase \in Settled
SettledOnce == resolutions <= 1
HumansOnlyAfterDeadlock == humansAsked => (rounds = MaxRounds /\ ~ParetoEnabled)
ParetoOnlyWhenOn == (phase \in {"pareto", "pareto picked"}) => ParetoEnabled
CompatibleNeverEscalates == overlap # "same region, conflicting" =>
    phase \notin {"task owner decides", "debate", "pareto", "owners asked"}
OwnerDecidesFirst == phase = "debate" => resolutions = 0
AlwaysSettles == <>(phase \in Settled)
====
