---- MODULE Task ----
\* One task on a repo board. The agent that claims it is its controller.
\* A lease keeps the claim alive; a slice (the 15-minute idea, SliceMax ticks here) bounds
\* how long the controller works before it checks in on the board.
\* A controller that stops before it is done (out of usage, session closed, laptop asleep, or a
\* lease that lapses) pauses the task with its work record. The same agent may resume it, or the
\* watcher offers it to one other agent, and the task owner may veto that offer.
\* StrictCheck: a write must match the live claim AND the task must still be running.
EXTENDS Naturals
CONSTANTS SliceMax, MaxSplits, StrictCheck
Agents == {"A", "B"}
None == "none"
VARIABLES state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed
vars == <<state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed>>

Init == /\ state = "ready" /\ controller = None /\ token = 0
        /\ myToken = [a \in Agents |-> 0] /\ slice = 0 /\ splits = 0
        /\ badWrite = FALSE /\ pausedBy = None /\ offeredTo = None /\ vetoed = FALSE

Accepts(a) == IF StrictCheck THEN (state = "working" /\ controller = a /\ myToken[a] = token)
              ELSE (myToken[a] = token /\ token > 0)

Unpaused == UNCHANGED <<pausedBy, offeredTo, vetoed>>

AgentClaims(a) == /\ state = "ready"
    /\ state' = "working" /\ controller' = a /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![a] = token + 1] /\ slice' = 0
    /\ UNCHANGED <<splits, badWrite>> /\ Unpaused

AgentWorks(a) == /\ myToken[a] # 0 /\ slice < SliceMax
    /\ (IF Accepts(a)
         THEN /\ slice' = slice + 1
              /\ badWrite' = (badWrite \/ state # "working" \/ controller # a)
              /\ UNCHANGED myToken
         ELSE /\ myToken' = [myToken EXCEPT ![a] = 0] /\ UNCHANGED <<slice, badWrite>>)
    /\ UNCHANGED <<state, controller, token, splits>> /\ Unpaused

ControllerStops == /\ state = "working"
    /\ state' = "paused" /\ pausedBy' = controller /\ controller' = None /\ slice' = 0
    /\ UNCHANGED <<token, myToken, splits, badWrite, offeredTo, vetoed>>

PausedAgentResumes(a) == /\ state \in {"paused", "offered"} /\ pausedBy = a
    /\ state' = "working" /\ controller' = a /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![a] = token + 1] /\ slice' = 0
    /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE
    /\ UNCHANGED <<splits, badWrite>>

WatcherOffers(b) == /\ state = "paused" /\ b # pausedBy /\ ~vetoed
    /\ state' = "offered" /\ offeredTo' = b
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy, vetoed>>

OwnerVetoes == /\ state = "offered"
    /\ state' = "paused" /\ offeredTo' = None /\ vetoed' = TRUE
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy>>

OfferExpires == /\ state = "offered"
    /\ state' = "paused" /\ offeredTo' = None
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy, vetoed>>

SuccessorClaims(b) == /\ state = "offered" /\ offeredTo = b
    /\ state' = "working" /\ controller' = b /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![b] = token + 1] /\ slice' = 0
    /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE
    /\ UNCHANGED <<splits, badWrite>>

ParkDeadline == /\ state = "paused"
    /\ state' = "ready" /\ pausedBy' = None /\ vetoed' = FALSE
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, offeredTo>>

ControllerChecksIn(a) == /\ state = "working" /\ controller = a /\ slice = SliceMax
    /\ \/ /\ slice' = 0 /\ UNCHANGED <<state, controller, splits>>
       \/ /\ splits < MaxSplits /\ splits' = splits + 1 /\ slice' = 0 /\ UNCHANGED <<state, controller>>
       \/ /\ state' = "completed" /\ controller' = None /\ UNCHANGED <<slice, splits>>
    /\ UNCHANGED <<token, myToken, badWrite>> /\ Unpaused

ControllerFinishes(a) == /\ state = "working" /\ Accepts(a)
    /\ state' = "completed" /\ controller' = None
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite>> /\ Unpaused

ControllerAsksAHuman(a) == /\ state = "working" /\ controller = a
    /\ state' = "blocked" /\ controller' = None
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite>> /\ Unpaused

HumanAnswers == /\ state = "blocked"
    /\ state' = "ready"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite>> /\ Unpaused

Done == /\ state = "completed" /\ UNCHANGED vars

Next == \/ \E a \in Agents : AgentClaims(a) \/ AgentWorks(a) \/ ControllerChecksIn(a)
                             \/ ControllerFinishes(a) \/ ControllerAsksAHuman(a)
                             \/ PausedAgentResumes(a) \/ WatcherOffers(a) \/ SuccessorClaims(a)
        \/ ControllerStops \/ OwnerVetoes \/ OfferExpires \/ ParkDeadline \/ HumanAnswers \/ Done

Bound == token <= 3

\* Rules the reader agreed to.
NoWriteWithoutLiveClaim == ~badWrite
SliceBounded == slice <= SliceMax
OneControllerWhileWorking == (state = "working") <=> (controller # None)
NoControllerWhenBlocked == state = "blocked" => controller = None
PausedWorkCanBeResumed == state \in {"paused", "offered"} => pausedBy # None
OfferedToSomeoneElse == state = "offered" => offeredTo \notin {None, pausedBy}
NoOfferAfterAVeto == vetoed => state # "offered"
====
