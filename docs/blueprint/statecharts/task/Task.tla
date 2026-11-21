---- MODULE Task ----
\* One task on a repo board. The agent that claims it is its controller.
\* A lease keeps the claim alive; a slice (the 15-minute idea, SliceMax ticks here) bounds
\* how long the controller works before it checks in on the board.
\* StrictCheck: a write must match the live claim AND the task must still be running.
EXTENDS Naturals
CONSTANTS SliceMax, MaxSplits, StrictCheck
Agents == {"A", "B"}
None == "none"
VARIABLES state, controller, token, myToken, slice, splits, badWrite
vars == <<state, controller, token, myToken, slice, splits, badWrite>>

Init == /\ state = "ready" /\ controller = None /\ token = 0
        /\ myToken = [a \in Agents |-> 0] /\ slice = 0 /\ splits = 0
        /\ badWrite = FALSE

Accepts(a) == IF StrictCheck THEN (state = "working" /\ controller = a /\ myToken[a] = token)
              ELSE (myToken[a] = token /\ token > 0)

AgentClaims(a) == /\ state = "ready"
    /\ state' = "working" /\ controller' = a /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![a] = token + 1] /\ slice' = 0
    /\ UNCHANGED <<splits, badWrite>>

AgentWorks(a) == /\ myToken[a] # 0 /\ slice < SliceMax
    /\ (IF Accepts(a)
         THEN /\ slice' = slice + 1
              /\ badWrite' = (badWrite \/ state # "working" \/ controller # a)
              /\ UNCHANGED myToken
         ELSE /\ myToken' = [myToken EXCEPT ![a] = 0] /\ UNCHANGED <<slice, badWrite>>)
    /\ UNCHANGED <<state, controller, token, splits>>

LeaseLapses == /\ state = "working"
    /\ state' = "ready" /\ controller' = None /\ slice' = 0
    /\ UNCHANGED <<token, myToken, splits, badWrite>>

ControllerChecksIn(a) == /\ state = "working" /\ controller = a /\ slice = SliceMax
    /\ \/ /\ slice' = 0 /\ UNCHANGED <<state, controller, splits>>
       \/ /\ splits < MaxSplits /\ splits' = splits + 1 /\ slice' = 0 /\ UNCHANGED <<state, controller>>
       \/ /\ state' = "completed" /\ controller' = None /\ UNCHANGED <<slice, splits>>
    /\ UNCHANGED <<token, myToken, badWrite>>

ControllerFinishes(a) == /\ state = "working" /\ Accepts(a)
    /\ state' = "completed" /\ controller' = None
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite>>

ControllerAsksAHuman(a) == /\ state = "working" /\ controller = a
    /\ state' = "blocked" /\ controller' = None
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite>>

HumanAnswers == /\ state = "blocked"
    /\ state' = "ready"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite>>

Done == /\ state = "completed" /\ UNCHANGED vars

Next == \/ \E a \in Agents : AgentClaims(a) \/ AgentWorks(a) \/ ControllerChecksIn(a)
                             \/ ControllerFinishes(a) \/ ControllerAsksAHuman(a)
        \/ LeaseLapses \/ HumanAnswers \/ Done

Bound == token <= 3

\* Rules the reader agreed to.
NoWriteWithoutLiveClaim == ~badWrite
SliceBounded == slice <= SliceMax
OneControllerWhileWorking == (state = "working") <=> (controller # None)
NoControllerWhenBlocked == state = "blocked" => controller = None
====
