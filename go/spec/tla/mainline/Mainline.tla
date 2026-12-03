---- MODULE Mainline ----
\* Two agents on two laptops, each with its own checkout of main, no worktrees.
\* Each agent changes one region of one file and pushes straight to main.
\* ReleaseAt: when an agent gives up its file intent ("commit" or "push").
\* SyncOnAcquire: whether an agent pulls main when it takes an intent.
\* ReleaseParked: whether a region the holder's session parked is released once its change is on main.
EXTENDS Naturals
CONSTANTS ReleaseAt, SyncOnAcquire, ReleaseParked
Agents == {"A", "B"}
Regions == {"r1", "r2"}
None == "none"
VARIABLES pc, want, intent, base, head, touched, conflict, live, landed
vars == <<pc, want, intent, base, head, touched, conflict, live, landed>>

Init == /\ pc = [a \in Agents |-> "idle"]
        /\ want = [a \in Agents |-> None]
        /\ intent = [r \in Regions |-> None]
        /\ base = [a \in Agents |-> 0]
        /\ head = 0
        /\ touched = [r \in Regions |-> 0]
        /\ conflict = FALSE
        /\ live = [a \in Agents |-> TRUE]
        /\ landed = [r \in Regions |-> FALSE]

Take(a, r) == /\ intent' = [intent EXCEPT ![r] = a]
              /\ pc' = [pc EXCEPT ![a] = "holding"]
              /\ landed' = [landed EXCEPT ![r] = FALSE]
              /\ base' = (IF SyncOnAcquire THEN [base EXCEPT ![a] = head] ELSE base)

AgentPlansAnEdit(a) == /\ live[a] /\ pc[a] = "idle" /\ want[a] = None
    /\ \E r \in Regions :
        /\ want' = [want EXCEPT ![a] = r]
        /\ IF intent[r] = None THEN Take(a, r)
           ELSE /\ pc' = [pc EXCEPT ![a] = "waiting"] /\ UNCHANGED <<intent, base, landed>>
    /\ UNCHANGED <<head, touched, conflict, live>>

WaitingAgentGetsTheRegion(a) == /\ live[a] /\ pc[a] = "waiting" /\ intent[want[a]] = None
    /\ Take(a, want[a])
    /\ UNCHANGED <<want, head, touched, conflict, live>>

AgentEdits(a) == /\ live[a] /\ pc[a] = "holding"
    /\ pc' = [pc EXCEPT ![a] = "edited"]
    /\ UNCHANGED <<want, intent, base, head, touched, conflict, live, landed>>

AgentCommits(a) == /\ live[a] /\ pc[a] = "edited"
    /\ pc' = [pc EXCEPT ![a] = "committed"]
    /\ intent' = (IF ReleaseAt = "commit" THEN [intent EXCEPT ![want[a]] = None] ELSE intent)
    /\ UNCHANGED <<want, base, head, touched, conflict, live, landed>>

\* The session stops: out of usage, closed, or the laptop asleep. Its task pauses and its intents park.
SessionStops(a) == /\ live[a] /\ pc[a] \in {"edited", "committed"}
    /\ live' = [live EXCEPT ![a] = FALSE]
    /\ UNCHANGED <<pc, want, intent, base, head, touched, conflict, landed>>

\* The owner's next session carries the paused task on.
SessionReturns(a) == /\ ~live[a]
    /\ live' = [live EXCEPT ![a] = TRUE]
    /\ UNCHANGED <<pc, want, intent, base, head, touched, conflict, landed>>

\* The commit reaches origin/main and the laptop's daemon, which watches the checkout whether or not the
\* session still runs, tells the hub. A parked intent is released here only when ReleaseParked.
ChangeReachesMain(a) == /\ pc[a] = "committed" /\ base[a] = head
    /\ head' = head + 1
    /\ touched' = [touched EXCEPT ![want[a]] = head + 1]
    /\ base' = [base EXCEPT ![a] = head + 1]
    /\ pc' = [pc EXCEPT ![a] = "pushed"]
    /\ landed' = [landed EXCEPT ![want[a]] = TRUE]
    /\ intent' = (IF ReleaseAt = "push" /\ (live[a] \/ ReleaseParked)
                  THEN [intent EXCEPT ![want[a]] = None] ELSE intent)
    /\ UNCHANGED <<want, conflict, live>>

AgentRebases(a) == /\ live[a] /\ pc[a] = "committed" /\ base[a] # head
    /\ conflict' = (conflict \/ touched[want[a]] > base[a])
    /\ base' = [base EXCEPT ![a] = head]
    /\ UNCHANGED <<pc, want, intent, head, touched, live, landed>>

Finished == /\ \A a \in Agents : pc[a] = "pushed"
            /\ UNCHANGED vars

Next == \/ \E a \in Agents : AgentPlansAnEdit(a) \/ WaitingAgentGetsTheRegion(a) \/ AgentEdits(a)
                             \/ AgentCommits(a) \/ ChangeReachesMain(a) \/ AgentRebases(a)
                             \/ SessionStops(a) \/ SessionReturns(a)
        \/ Finished

\* Rules the reader agreed to.
NoRebaseConflict == ~conflict
EditsOnlyUnderIntent == \A a \in Agents :
    pc[a] \in {"holding", "edited"} => intent[want[a]] = a
OneHolderPerRegion == \A a, b \in Agents :
    (a # b /\ pc[a] \in {"holding","edited"} /\ pc[b] \in {"holding","edited"}) => want[a] # want[b]
NothingHeldOnMain == \A r \in Regions : landed[r] => intent[r] = None
====
