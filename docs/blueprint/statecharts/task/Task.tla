---- MODULE Task ----
EXTENDS Naturals
CONSTANTS SliceMax, MaxSplits, StrictCheck, FollowBoard, Suggestions, OnlyReadersMoveIt
Agents == {"A", "B"}
None == "none"
Held == {"working", "paused", "offered", "suggested"}
VARIABLES state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed, board, staleWrite,
          submitter, accepted, told, lastBy, earlyHeard, movedByOutsider
vars == <<state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed, board, staleWrite,
          submitter, accepted, told, lastBy, earlyHeard, movedByOutsider>>
hubVars == <<state, controller, token, myToken, slice, splits, badWrite, pausedBy, offeredTo, vetoed>>
planVars == <<submitter, accepted, told, earlyHeard, movedByOutsider>>

Init == /\ submitter \in {"reader", "member"}
        /\ state = IF Suggestions /\ submitter = "member" THEN "suggested" ELSE "ready"
        /\ board = IF Suggestions /\ submitter = "member" THEN "hub" ELSE "ready"
        /\ accepted = (submitter = "reader") /\ told = FALSE /\ lastBy = "hub"
        /\ earlyHeard = FALSE /\ movedByOutsider = FALSE
        /\ controller = None /\ token = 0
        /\ myToken = [a \in Agents |-> 0] /\ slice = 0 /\ splits = 0
        /\ badWrite = FALSE /\ pausedBy = None /\ offeredTo = None /\ vetoed = FALSE
        /\ staleWrite = FALSE

Accepts(a) == /\ IF StrictCheck THEN (state = "working" /\ controller = a /\ myToken[a] = token)
                 ELSE (myToken[a] = token /\ token > 0)
              /\ (FollowBoard => board = "hub")

Unpaused == UNCHANGED <<pausedBy, offeredTo, vetoed>>
BoardStays == UNCHANGED <<board, staleWrite, lastBy>>
Plan == UNCHANGED planVars

HubTellsAgents == /\ state = "ready" /\ ~told
    /\ told' = TRUE /\ earlyHeard' = (earlyHeard \/ ~accepted)
    /\ UNCHANGED <<hubVars, submitter, accepted, movedByOutsider>> /\ BoardStays

AgentClaims(a) == /\ state = "ready" /\ board = "ready"
    /\ state' = "working" /\ controller' = a /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![a] = token + 1] /\ slice' = 0
    /\ board' = "hub" /\ lastBy' = "hub"
    /\ earlyHeard' = (earlyHeard \/ ~accepted)
    /\ UNCHANGED <<splits, badWrite, staleWrite, submitter, accepted, told, movedByOutsider>> /\ Unpaused

ReaderAccepts == /\ state = "suggested" /\ board = "hub"
    /\ state' = "ready" /\ accepted' = TRUE /\ board' = "ready" /\ lastBy' = "hub"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, staleWrite, submitter, told, earlyHeard,
                   movedByOutsider>> /\ Unpaused

ReaderDeclines == /\ state = "suggested" /\ board = "hub"
    /\ state' = "declined" /\ board' = "failed" /\ lastBy' = "hub"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, staleWrite>> /\ Unpaused /\ Plan

AgentWorks(a) == /\ myToken[a] # 0 /\ slice < SliceMax
    /\ (IF Accepts(a)
         THEN /\ slice' = slice + 1
              /\ badWrite' = (badWrite \/ state # "working" \/ controller # a)
              /\ staleWrite' = (staleWrite \/ board # "hub")
              /\ UNCHANGED myToken
         ELSE /\ myToken' = [myToken EXCEPT ![a] = 0] /\ UNCHANGED <<slice, badWrite, staleWrite>>)
    /\ UNCHANGED <<state, controller, token, splits, board, lastBy>> /\ Unpaused /\ Plan

ControllerStops == /\ state = "working"
    /\ state' = "paused" /\ pausedBy' = controller /\ controller' = None /\ slice' = 0
    /\ UNCHANGED <<token, myToken, splits, badWrite, offeredTo, vetoed>> /\ BoardStays /\ Plan

PausedAgentResumes(a) == /\ state \in {"paused", "offered"} /\ pausedBy = a
    /\ state' = "working" /\ controller' = a /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![a] = token + 1] /\ slice' = 0
    /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE
    /\ UNCHANGED <<splits, badWrite>> /\ BoardStays /\ Plan

WatcherOffers(b) == /\ state = "paused" /\ b # pausedBy /\ ~vetoed
    /\ state' = "offered" /\ offeredTo' = b
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy, vetoed>> /\ BoardStays /\ Plan

OwnerVetoes == /\ state = "offered"
    /\ state' = "paused" /\ offeredTo' = None /\ vetoed' = TRUE
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy>> /\ BoardStays /\ Plan

OfferExpires == /\ state = "offered"
    /\ state' = "paused" /\ offeredTo' = None
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, pausedBy, vetoed>> /\ BoardStays /\ Plan

SuccessorClaims(b) == /\ state = "offered" /\ offeredTo = b
    /\ state' = "working" /\ controller' = b /\ token' = token + 1
    /\ myToken' = [myToken EXCEPT ![b] = token + 1] /\ slice' = 0
    /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE
    /\ UNCHANGED <<splits, badWrite>> /\ BoardStays /\ Plan

ParkDeadline == /\ state = "paused" /\ board = "hub"
    /\ state' = "ready" /\ pausedBy' = None /\ vetoed' = FALSE /\ board' = "ready" /\ lastBy' = "hub"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, offeredTo, staleWrite>> /\ Plan

ControllerChecksIn(a) == /\ state = "working" /\ controller = a /\ slice = SliceMax
    /\ (FollowBoard => board = "hub")
    /\ \/ /\ slice' = 0 /\ UNCHANGED <<state, controller, splits, board, lastBy>>
       \/ /\ splits < MaxSplits /\ splits' = splits + 1 /\ slice' = 0 /\ UNCHANGED <<state, controller, board, lastBy>>
       \/ /\ board = "hub" /\ state' = "completed" /\ controller' = None /\ board' = "completed" /\ lastBy' = "hub"
          /\ UNCHANGED <<slice, splits>>
    /\ UNCHANGED <<token, myToken, badWrite, staleWrite>> /\ Unpaused /\ Plan

ControllerFinishes(a) == /\ state = "working" /\ Accepts(a) /\ board = "hub"
    /\ state' = "completed" /\ controller' = None /\ board' = "completed" /\ lastBy' = "hub"
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite, staleWrite>> /\ Unpaused /\ Plan

ControllerAsksAHuman(a) == /\ state = "working" /\ controller = a /\ board = "hub"
    /\ state' = "blocked" /\ controller' = None /\ board' = "blocked" /\ lastBy' = "hub"
    /\ UNCHANGED <<token, myToken, slice, splits, badWrite, staleWrite>> /\ Unpaused /\ Plan

HumanAnswers == /\ state = "blocked" /\ board = "blocked"
    /\ state' = "ready" /\ board' = "ready" /\ lastBy' = "hub"
    /\ UNCHANGED <<controller, token, myToken, slice, splits, badWrite, staleWrite>> /\ Unpaused /\ Plan

BoardMoves(by) == /\ \/ board = "ready" /\ board' = "other"
                     \/ board = "other" /\ board' \in {"ready", "completed", "failed"}
                     \/ board = "failed" /\ board' = "ready"
                     \/ board \notin {"completed", "canceled"} /\ board' = "canceled"
                  /\ lastBy' = by
                  /\ UNCHANGED <<hubVars, staleWrite>> /\ Plan

HubClaimLapses == /\ board = "hub" /\ board' = "ready" /\ lastBy' = "hub"
                  /\ UNCHANGED <<hubVars, staleWrite>> /\ Plan

HubRetakesItsClaim == /\ FollowBoard /\ board = "ready" /\ lastBy = "hub" /\ state \in Held
    /\ board' = "hub"
    /\ UNCHANGED <<hubVars, staleWrite, lastBy>> /\ Plan

Settled == \/ board = "hub"
           \/ (board = "ready" /\ state = "ready") \/ (board = "other" /\ state = "taken")
           \/ (board = "failed" /\ state = "declined")
           \/ (board = state /\ board \in {"blocked", "completed", "failed", "canceled"})

Withdrawn == state \in {"suggested", "declined"} /\ board = "canceled"
Resubmitted == state = "declined" /\ board = "ready"
Permitted == lastBy = "reader" \/ Withdrawn \/ Resubmitted \/ ~OnlyReadersMoveIt

Mirror == CASE state = "ready" -> "ready"
            [] state = "taken" -> "other"
            [] state = "declined" -> "failed"
            [] state \in {"blocked", "failed"} -> state
            [] OTHER -> "hub"

HubFollowsBoard == /\ FollowBoard /\ ~Settled /\ lastBy # "hub" /\ state \notin {"completed", "canceled"}
    /\ Permitted
    /\ (IF Resubmitted
          THEN /\ state' = "suggested" /\ board' = "hub" /\ lastBy' = "hub"
               /\ UNCHANGED <<accepted, movedByOutsider>>
          ELSE /\ \/ board = "ready" /\ state' = "ready"
                  \/ board = "other" /\ state' = "taken"
                  \/ board = "blocked" /\ state' = "blocked"
                  \/ board = "completed" /\ state' = "completed"
                  \/ board = "failed" /\ state' = "failed"
                  \/ board = "canceled" /\ state' = "canceled"
               /\ accepted' = (accepted \/ lastBy = "reader")
               /\ movedByOutsider' = (movedByOutsider \/ (lastBy = "member" /\ ~Withdrawn))
               /\ UNCHANGED <<board, lastBy>>)
    /\ controller' = None /\ pausedBy' = None /\ offeredTo' = None /\ vetoed' = FALSE /\ slice' = 0
    /\ UNCHANGED <<token, myToken, splits, badWrite, staleWrite, submitter, told, earlyHeard>>

HubPutsBoardBack == /\ FollowBoard /\ ~Settled /\ lastBy = "member" /\ ~Permitted
    /\ state \notin {"completed", "canceled"}
    /\ board' = Mirror /\ lastBy' = "hub"
    /\ UNCHANGED <<hubVars, staleWrite>> /\ Plan

Done == /\ state \in {"completed", "canceled"} /\ UNCHANGED vars

Next == \/ \E a \in Agents : AgentClaims(a) \/ AgentWorks(a) \/ ControllerChecksIn(a)
                             \/ ControllerFinishes(a) \/ ControllerAsksAHuman(a)
                             \/ PausedAgentResumes(a) \/ WatcherOffers(a) \/ SuccessorClaims(a)
        \/ ControllerStops \/ OwnerVetoes \/ OfferExpires \/ ParkDeadline \/ HumanAnswers
        \/ HubTellsAgents \/ ReaderAccepts \/ ReaderDeclines
        \/ \E by \in {"reader", "member"} : BoardMoves(by)
        \/ HubClaimLapses \/ HubRetakesItsClaim \/ HubFollowsBoard \/ HubPutsBoardBack \/ Done

Bound == token <= 3

NoWriteWithoutLiveClaim == ~badWrite
SliceBounded == slice <= SliceMax
OneControllerWhileWorking == (state = "working") <=> (controller # None)
NoControllerWhenBlocked == state = "blocked" => controller = None
PausedWorkCanBeResumed == state \in {"paused", "offered"} => pausedBy # None
OfferedToSomeoneElse == state = "offered" => offeredTo \notin {None, pausedBy}
NoOfferAfterAVeto == vetoed => state # "offered"
NoWriteOnceBoardEndsTheClaim == ~staleWrite
NothingEndsInTheHubBeforeBoard == state \in {"completed", "canceled"} => board = state
NoAgentHearsOfAnUnacceptedSuggestion == ~earlyHeard
NoTaskMovedByANonReader == ~movedByOutsider
====
