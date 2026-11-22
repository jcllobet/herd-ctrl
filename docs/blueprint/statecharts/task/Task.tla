---- MODULE Task ----
\* One task on a repo board. The agent that claims it is its controller.
\* A lease keeps the claim alive; a slice (the 15-minute idea, SliceMax ticks here) bounds
\* how long the controller works before it checks in on the board.
\* A controller that stops before it is done (out of usage, session closed, laptop asleep, or a
\* lease that lapses) pauses the task with its work record. The same agent may resume it, or the
\* watcher offers it to one other agent, and the task owner may veto that offer.
\* StrictCheck: a write must match the live claim AND the task must still be running.
EXTENDS Naturals
CONSTANTS SliceMax, MaxSplits, StrictCheck, FollowBoard
Agents == {"A", "B"}
None == "none"
VARIABLES state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed, board, staleWrite
vars == <<state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed, board, staleWrite>>
hubVars == <<state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed>>

Init == /\ state = "ready" /\ controller = None /\ token = 0
        /\ myToken = [a \in Agents |-> 0] /\ slice = 0 /\ splits = 0
        /\ badWrite = FALSE /\ pausedBy = None /\ offeredTo = None /\ vetoed = FALSE
        /\ board = "ready" /\ staleWrite = FALSE

Accepts(a) == /\ IF StrictCheck THEN (state = "working" /\ controller = a /\ myToken[a] = token)
                 ELSE (myToken[a] = token /\ token > 0)
              /\ (FollowBoard => board = "hub")

Unpaused == UNCHANGED <<pausedBy, offeredTo, vetoed>>
BoardStays == UNCHANGED <<board, staleWrite>>

AgentClaims(a) == /\ state = "ready" /\ board = "ready"
    /\ state' = "working" /\ controller' = a /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![a] = token + 1] /\ slice' = 0
    /\ board' = "hub"
    /\ UNCHANGED <<splits, badWrite, staleWrite>> /\ Unpaused

AgentWorks(a) == /\ myToken[a] # 0 /\ slice < SliceMax
    /\ (IF Accepts(a)
         THEN /\ slice' = slice + 1
              /\ badWrite' = (badWrite \/ state # "working" \/ controller # a)
              /\ staleWrite' = (staleWrite \/ board # "hub")
              /\ UNCHANGED myToken
         ELSE /\ myToken' = [myToken EXCEPT ![a] = 0] /\ UNCHANGED <<slice, badWrite, staleWrite>>)
    /\ UNCHANGED <<state, controller, token, splits, board>> /\ Unpaused

ControllerStops == /\ state = "working"
    /\ state' = "paused" /\ pausedBy' = controller /\ controller' = None /\ slice' = 0
    /\ UNCHANGED <<token, myToken, splits, badWrite, offeredTo, vetoed>> /\ BoardStays

PausedAgentResumes(a) == /\ state \in {"paused", "offered"} /\ pausedBy = a
    /\ state' = "working" /\ controller' = a /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![a] = token + 1] /\ slice' = 0
    /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE
    /\ UNCHANGED <<splits, badWrite>> /\ BoardStays

WatcherOffers(b) == /\ state = "paused" /\ b # pausedBy /\ ~vetoed
    /\ state' = "offered" /\ offeredTo' = b
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy, vetoed>> /\ BoardStays

OwnerVetoes == /\ state = "offered"
    /\ state' = "paused" /\ offeredTo' = None /\ vetoed' = TRUE
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy>> /\ BoardStays

OfferExpires == /\ state = "offered"
    /\ state' = "paused" /\ offeredTo' = None
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy, vetoed>> /\ BoardStays

SuccessorClaims(b) == /\ state = "offered" /\ offeredTo = b
    /\ state' = "working" /\ controller' = b /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![b] = token + 1] /\ slice' = 0
    /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE
    /\ UNCHANGED <<splits, badWrite>> /\ BoardStays

ParkDeadline == /\ state = "paused" /\ board = "hub"
    /\ state' = "ready" /\ pausedBy' = None /\ vetoed' = FALSE /\ board' = "ready"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, offeredTo, staleWrite>>

ControllerChecksIn(a) == /\ state = "working" /\ controller = a /\ slice = SliceMax
    /\ (FollowBoard => board = "hub")
    /\ \/ /\ slice' = 0 /\ UNCHANGED <<state, controller, splits, board>>
       \/ /\ splits < MaxSplits /\ splits' = splits + 1 /\ slice' = 0 /\ UNCHANGED <<state, controller, board>>
       \/ /\ board = "hub" /\ state' = "completed" /\ controller' = None /\ board' = "completed"
          /\ UNCHANGED <<slice, splits>>
    /\ UNCHANGED <<token, myToken, badWrite, staleWrite>> /\ Unpaused

ControllerFinishes(a) == /\ state = "working" /\ Accepts(a) /\ board = "hub"
    /\ state' = "completed" /\ controller' = None /\ board' = "completed"
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite, staleWrite>> /\ Unpaused

ControllerAsksAHuman(a) == /\ state = "working" /\ controller = a /\ board = "hub"
    /\ state' = "blocked" /\ controller' = None /\ board' = "blocked"
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite, staleWrite>> /\ Unpaused

HumanAnswers == /\ state = "blocked" /\ board = "blocked"
    /\ state' = "ready" /\ board' = "ready"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, staleWrite>> /\ Unpaused

BoardMoves == /\ \/ board = "ready" /\ board' = "other"
                 \/ board = "other" /\ board' \in {"ready", "completed", "failed"}
                 \/ board = "hub" /\ board' = "ready"
                 \/ board = "failed" /\ board' = "ready"
                 \/ board \notin {"completed", "canceled"} /\ board' = "canceled"
              /\ UNCHANGED <<hubVars, staleWrite>>

Settled == board = "hub" \/ (board = "ready" /\ state = "ready") \/ (board = "other" /\ state = "taken")
           \/ (board = state /\ board \in {"blocked", "completed", "failed", "canceled"})

HubFollowsBoard == /\ FollowBoard /\ ~Settled /\ state \notin {"completed", "canceled"}
    /\ \/ board = "ready" /\ state' = "ready"
       \/ board = "other" /\ state' = "taken"
       \/ board = "blocked" /\ state' = "blocked"
       \/ board = "completed" /\ state' = "completed"
       \/ board = "failed" /\ state' = "failed"
       \/ board = "canceled" /\ state' = "canceled"
    /\ controller' = None /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE /\ slice' = 0
    /\ UNCHANGED <<token, myToken, splits, badWrite, board, staleWrite>>

Done == /\ state \in {"completed", "canceled"} /\ UNCHANGED vars

Next == \/ \E a \in Agents : AgentClaims(a) \/ AgentWorks(a) \/ ControllerChecksIn(a)
                             \/ ControllerFinishes(a) \/ ControllerAsksAHuman(a)
                             \/ PausedAgentResumes(a) \/ WatcherOffers(a) \/ SuccessorClaims(a)
        \/ ControllerStops \/ OwnerVetoes \/ OfferExpires \/ ParkDeadline \/ HumanAnswers
        \/ BoardMoves \/ HubFollowsBoard \/ Done

Bound == token <= 3

\* Rules the reader agreed to.
NoWriteWithoutLiveClaim == ~badWrite
SliceBounded == slice <= SliceMax
OneControllerWhileWorking == (state = "working") <=> (controller # None)
NoControllerWhenBlocked == state = "blocked" => controller = None
PausedWorkCanBeResumed == state \in {"paused", "offered"} => pausedBy # None
OfferedToSomeoneElse == state = "offered" => offeredTo \notin {None, pausedBy}
NoOfferAfterAVeto == vetoed => state # "offered"
NoWriteOnceBoardEndsTheClaim == ~staleWrite
NothingEndsInTheHubBeforeBoard == state \in {"completed", "canceled"} => board = state
====
