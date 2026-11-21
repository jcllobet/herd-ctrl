---- MODULE Handoff ----
\* Jesus's agent A controls a task. When the controller runs out of usage its daemon pauses the task.
\* The watcher on the hub offers the paused task to one other member agent whose owner can read the
\* repository and opted in. Here that is Jan's agent B. The paused agent's owner may veto the offer.
\* The agent that paused may resume instead. Each agent runs under its own owner's account.
\* SingleClaim: a claim names the offer and wins only while that offer is open.
\* CheckUsage: the watcher offers, and an agent claims, only with usage left.
\* Fence: a write is accepted only from the current controller with the current claim.
EXTENDS Naturals, FiniteSets
CONSTANTS SingleClaim, CheckUsage, Fence, MaxHops, MaxStops, MaxOffers
Agents == {"A", "B"}
None == "none"
VARIABLES task, ctl, pausedBy, usage, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers,
          staleWrite, overSuccessor, takenAfterVeto
vars == <<task, ctl, pausedBy, usage, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers,
          staleWrite, overSuccessor, takenAfterVeto>>

Init == /\ task = "working" /\ ctl = "A" /\ pausedBy = None
        /\ usage \in [Agents -> BOOLEAN] /\ usage["A"]
        /\ epoch = 1 /\ myEpoch = [a \in Agents |-> IF a = "A" THEN 1 ELSE 0]
        /\ offers = {} /\ hops = 0 /\ stops = 0 /\ tries = 0 /\ vetoed = FALSE /\ takers = {}
        /\ staleWrite = FALSE /\ overSuccessor = FALSE /\ takenAfterVeto = FALSE

Accepts(a) == IF Fence THEN (task = "working" /\ ctl = a /\ myEpoch[a] = epoch) ELSE myEpoch[a] > 0

ControllerRunsOut == /\ task = "working" /\ (stops < MaxStops \/ ~usage[ctl])
    /\ usage' = [usage EXCEPT ![ctl] = FALSE]
    /\ task' = "paused" /\ pausedBy' = ctl /\ ctl' = None
    /\ stops' = stops + 1 /\ takers' = {} /\ vetoed' = FALSE
    /\ UNCHANGED <<epoch, myEpoch, offers, hops, tries, staleWrite, overSuccessor, takenAfterVeto>>

UsageResets(a) == /\ ~usage[a]
    /\ usage' = [usage EXCEPT ![a] = TRUE]
    /\ UNCHANGED <<task, ctl, pausedBy, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers, staleWrite, overSuccessor, takenAfterVeto>>

OtherWorkUsesItUp(a) == /\ usage[a] /\ a # ctl
    /\ usage' = [usage EXCEPT ![a] = FALSE]
    /\ UNCHANGED <<task, ctl, pausedBy, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers, staleWrite, overSuccessor, takenAfterVeto>>

AgentWrites(a) == /\ myEpoch[a] > 0 /\ usage[a]
    /\ (IF Accepts(a)
          THEN /\ staleWrite' = (staleWrite \/ ctl # a \/ task # "working")
               /\ overSuccessor' = (overSuccessor \/ ctl \notin {a, None})
               /\ UNCHANGED myEpoch
          ELSE /\ myEpoch' = [myEpoch EXCEPT ![a] = 0]
               /\ UNCHANGED <<staleWrite, overSuccessor>>)
    /\ UNCHANGED <<task, ctl, pausedBy, usage, epoch, offers, hops, stops, tries, vetoed, takers, takenAfterVeto>>

WatcherOffers(b) == /\ task = "paused" /\ ~vetoed /\ b # pausedBy
    /\ hops < MaxHops /\ tries < MaxOffers
    /\ (CheckUsage => usage[b])
    /\ task' = "offered" /\ tries' = tries + 1
    /\ offers' = (IF SingleClaim THEN {b} ELSE offers \cup {b})
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, hops, stops, vetoed, takers, staleWrite, overSuccessor, takenAfterVeto>>

OwnerVetoes == /\ task = "offered"
    /\ task' = "paused" /\ vetoed' = TRUE
    /\ offers' = (IF SingleClaim THEN {} ELSE offers)
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, hops, stops, tries, takers, staleWrite, overSuccessor, takenAfterVeto>>

OfferExpires == /\ task = "offered"
    /\ task' = "paused"
    /\ offers' = (IF SingleClaim THEN {} ELSE offers)
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, hops, stops, tries, vetoed, takers, staleWrite, overSuccessor, takenAfterVeto>>

Takes(a) == /\ task' = "working" /\ ctl' = a /\ epoch' = epoch + 1
    /\ myEpoch' = [myEpoch EXCEPT ![a] = epoch + 1]
    /\ pausedBy' = None /\ takers' = takers \cup {a}

PausedAgentResumes(a) == /\ task \in {"paused", "offered"} /\ pausedBy = a /\ usage[a]
    /\ Takes(a)
    /\ offers' = (IF SingleClaim THEN {} ELSE offers)
    /\ UNCHANGED <<usage, hops, stops, tries, vetoed, staleWrite, overSuccessor, takenAfterVeto>>

SuccessorClaims(b) == /\ b \in offers
    /\ (SingleClaim => task = "offered")
    /\ (CheckUsage => usage[b])
    /\ Takes(b)
    /\ hops' = hops + 1 /\ offers' = offers \ {b}
    /\ takenAfterVeto' = (takenAfterVeto \/ vetoed)
    /\ UNCHANGED <<usage, stops, tries, vetoed, staleWrite, overSuccessor>>

ControllerFinishes == /\ task = "working" /\ usage[ctl]
    /\ task' = "done" /\ ctl' = None /\ myEpoch' = [myEpoch EXCEPT ![ctl] = 0]
    /\ UNCHANGED <<pausedBy, usage, epoch, offers, hops, stops, tries, vetoed, takers, staleWrite, overSuccessor, takenAfterVeto>>

ParkDeadline == /\ task = "paused"
    /\ task' = "back on the board"
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers, staleWrite, overSuccessor, takenAfterVeto>>

Done == /\ task \in {"done", "back on the board"} /\ UNCHANGED vars

Next == \/ ControllerRunsOut \/ OwnerVetoes \/ OfferExpires \/ ControllerFinishes \/ ParkDeadline \/ Done
        \/ \E a \in Agents : \/ UsageResets(a) \/ OtherWorkUsesItUp(a) \/ AgentWrites(a)
                             \/ WatcherOffers(a) \/ PausedAgentResumes(a) \/ SuccessorClaims(a)
Spec == Init /\ [][Next]_vars
        /\ WF_vars(ControllerFinishes) /\ WF_vars(ParkDeadline) /\ WF_vars(OfferExpires)
        /\ WF_vars(\E a \in Agents : UsageResets(a))

\* Rules the reader agreed to.
AtMostOneTakeoverPerPause == Cardinality(takers) <= 1
NoHandoffToAnAgentOutOfUsage == task = "working" => usage[ctl]
NoWriteFromAFormerController == ~staleWrite
NoWriteOverTheSuccessor == ~overSuccessor
NoTakeoverAfterVeto == ~takenAfterVeto
OneControllerWhileWorking == (task = "working") <=> (ctl # None)
EveryPauseEnds == <>(task \in {"done", "back on the board"})
====
