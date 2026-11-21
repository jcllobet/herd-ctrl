---- MODULE WorkRecord ----
\* Jesus's agent A works on one task on main and edits the regions it holds. Its daemon saves the
\* uncommitted edits off the laptop as a snapshot and posts a work record in the task thread.
\* A can stop (out of usage, session closed, laptop asleep or crashed). A paused task is resumed
\* by A or handed to Jan's agent B. Another task's agent C wants the same region.
\* CarryRecord: the successor starts from the latest work record, not from main.
\* IntentRule: "task" parks the intent on the task while it is paused and moves it with the task;
\* "lapse" releases it when the lease lapses; "agent" keeps it with the agent until it pushes.
EXTENDS Naturals
CONSTANTS CarryRecord, IntentRule, MaxEdits, MaxStops
VARIABLES task, laptop, edits, saved, onMain, holder, base, stops, late, cOverSavedWork
vars == <<task, laptop, edits, saved, onMain, holder, base, stops, late, cOverSavedWork>>

Live == {"A working", "paused", "B working"}

Init == /\ task = "A working" /\ laptop = "awake" /\ edits = 0 /\ saved = 0 /\ onMain = 0
        /\ holder = "A" /\ base = 0 /\ stops = 0 /\ late = 0 /\ cOverSavedWork = FALSE

AEdits == /\ task = "A working" /\ laptop = "awake" /\ holder = "A" /\ edits < MaxEdits
    /\ edits' = edits + 1
    /\ UNCHANGED <<task, laptop, saved, onMain, holder, base, stops, late, cOverSavedWork>>

DaemonSnapshots == /\ task \in {"A working", "paused"} /\ laptop = "awake" /\ saved < edits
    /\ saved' = edits
    /\ UNCHANGED <<task, laptop, edits, onMain, holder, base, stops, late, cOverSavedWork>>

AFinishes == /\ task = "A working" /\ laptop = "awake" /\ holder = "A" /\ edits = MaxEdits
    /\ onMain' = edits /\ task' = "done" /\ holder' = "none"
    /\ UNCHANGED <<laptop, edits, saved, base, stops, late, cOverSavedWork>>

LaptopWakes == /\ laptop = "asleep"
    /\ laptop' = "awake"
    /\ UNCHANGED <<task, edits, saved, onMain, holder, base, stops, late, cOverSavedWork>>

AStops == /\ task = "A working" /\ stops < MaxStops
    /\ task' = "paused" /\ stops' = stops + 1 /\ laptop' \in {"awake", "asleep"}
    /\ holder' = (CASE IntentRule = "task" -> "task"
                    [] IntentRule = "lapse" -> "none"
                    [] OTHER -> holder)
    /\ UNCHANGED <<edits, saved, onMain, base, late, cOverSavedWork>>

AResumes == /\ task = "paused" /\ laptop = "awake" /\ holder \in {"A", "task", "none"}
    /\ task' = "A working" /\ holder' = "A"
    /\ UNCHANGED <<laptop, edits, saved, onMain, base, stops, late, cOverSavedWork>>

HandedToB == /\ task = "paused"
    /\ task' = "B working"
    /\ base' = (IF CarryRecord THEN saved ELSE onMain)
    /\ holder' = (CASE holder = "task" -> "B"
                    [] holder = "none" -> "B"
                    [] OTHER -> holder)
    /\ UNCHANGED <<laptop, edits, saved, onMain, stops, late, cOverSavedWork>>

LateWorkPosted == /\ task \in {"B working", "done"} /\ laptop = "awake" /\ late < edits /\ saved < edits
    /\ late' = edits
    /\ base' = (IF task = "B working" /\ CarryRecord THEN edits ELSE base)
    /\ UNCHANGED <<task, laptop, edits, saved, onMain, holder, stops, cOverSavedWork>>

BFinishes == /\ task = "B working" /\ holder = "B"
    /\ onMain' = base /\ task' = "done" /\ holder' = "none"
    /\ UNCHANGED <<laptop, edits, saved, base, stops, late, cOverSavedWork>>

CEditsTheRegion == /\ holder = "none" /\ task \in Live
    /\ cOverSavedWork' = (cOverSavedWork \/ saved > onMain)
    /\ UNCHANGED <<task, laptop, edits, saved, onMain, holder, base, stops, late>>

ParkDeadline == /\ task = "paused" /\ IntentRule # "agent"
    /\ task' = "back on the board" /\ holder' = "none"
    /\ UNCHANGED <<laptop, edits, saved, onMain, base, stops, late, cOverSavedWork>>

Done == /\ task \in {"done", "back on the board"} /\ UNCHANGED vars

Next == \/ AEdits \/ DaemonSnapshots \/ AFinishes \/ LaptopWakes \/ AStops
        \/ AResumes \/ HandedToB \/ LateWorkPosted \/ BFinishes \/ CEditsTheRegion \/ ParkDeadline \/ Done
Spec == Init /\ [][Next]_vars
        /\ WF_vars(AFinishes) /\ WF_vars(BFinishes) /\ WF_vars(ParkDeadline) /\ WF_vars(LaptopWakes)
        /\ WF_vars(DaemonSnapshots) /\ WF_vars(AEdits)

\* Rules the reader agreed to.
NoSavedWorkLost == task = "done" => onMain >= saved
IntentFollowsTheTask == \/ holder \in {"none", "task"}
                        \/ holder = "A" /\ task = "A working"
                        \/ holder = "B" /\ task = "B working"
NoEditOverSavedWork == ~cOverSavedWork
EveryTaskEnds == <>(task \in {"done", "back on the board"})
====
