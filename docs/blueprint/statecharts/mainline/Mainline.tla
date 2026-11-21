---- MODULE Mainline ----
\* Two agents on two laptops, each with its own checkout of main, no worktrees.
\* Each agent changes one region of one file and pushes straight to main.
\* ReleaseAt: when an agent gives up its file intent ("commit" or "push").
\* SyncOnAcquire: whether an agent pulls main when it takes an intent.
EXTENDS Naturals
CONSTANTS ReleaseAt, SyncOnAcquire
Agents == {"A", "B"}
Regions == {"r1", "r2"}
None == "none"
VARIABLES pc, want, intent, base, head, touched, conflict
vars == <<pc, want, intent, base, head, touched, conflict>>

Init == /\ pc = [a \in Agents |-> "idle"]
        /\ want = [a \in Agents |-> None]
        /\ intent = [r \in Regions |-> None]
        /\ base = [a \in Agents |-> 0]
        /\ head = 0
        /\ touched = [r \in Regions |-> 0]
        /\ conflict = FALSE

Take(a, r) == /\ intent' = [intent EXCEPT ![r] = a]
              /\ pc' = [pc EXCEPT ![a] = "holding"]
              /\ base' = (IF SyncOnAcquire THEN [base EXCEPT ![a] = head] ELSE base)

AgentPlansAnEdit(a) == /\ pc[a] = "idle" /\ want[a] = None
    /\ \E r \in Regions :
        /\ want' = [want EXCEPT ![a] = r]
        /\ IF intent[r] = None THEN Take(a, r)
           ELSE /\ pc' = [pc EXCEPT ![a] = "waiting"] /\ UNCHANGED <<intent, base>>
    /\ UNCHANGED <<head, touched, conflict>>

WaitingAgentGetsTheRegion(a) == /\ pc[a] = "waiting" /\ intent[want[a]] = None
    /\ Take(a, want[a])
    /\ UNCHANGED <<want, head, touched, conflict>>

AgentEdits(a) == /\ pc[a] = "holding"
    /\ pc' = [pc EXCEPT ![a] = "edited"]
    /\ UNCHANGED <<want, intent, base, head, touched, conflict>>

AgentCommits(a) == /\ pc[a] = "edited"
    /\ pc' = [pc EXCEPT ![a] = "committed"]
    /\ intent' = (IF ReleaseAt = "commit" THEN [intent EXCEPT ![want[a]] = None] ELSE intent)
    /\ UNCHANGED <<want, base, head, touched, conflict>>

AgentPushes(a) == /\ pc[a] = "committed" /\ base[a] = head
    /\ head' = head + 1
    /\ touched' = [touched EXCEPT ![want[a]] = head + 1]
    /\ base' = [base EXCEPT ![a] = head + 1]
    /\ pc' = [pc EXCEPT ![a] = "pushed"]
    /\ intent' = (IF ReleaseAt = "push" THEN [intent EXCEPT ![want[a]] = None] ELSE intent)
    /\ UNCHANGED <<want, conflict>>

AgentRebases(a) == /\ pc[a] = "committed" /\ base[a] # head
    /\ conflict' = (conflict \/ touched[want[a]] > base[a])
    /\ base' = [base EXCEPT ![a] = head]
    /\ UNCHANGED <<pc, want, intent, head, touched>>

Finished == /\ \A a \in Agents : pc[a] = "pushed"
            /\ UNCHANGED vars

Next == \/ \E a \in Agents : AgentPlansAnEdit(a) \/ WaitingAgentGetsTheRegion(a) \/ AgentEdits(a)
                             \/ AgentCommits(a) \/ AgentPushes(a) \/ AgentRebases(a)
        \/ Finished

\* Rules the reader agreed to.
NoRebaseConflict == ~conflict
EditsOnlyUnderIntent == \A a \in Agents :
    pc[a] \in {"holding", "edited"} => intent[want[a]] = a
OneHolderPerRegion == \A a, b \in Agents :
    (a # b /\ pc[a] \in {"holding","edited"} /\ pc[b] \in {"holding","edited"}) => want[a] # want[b]
====
