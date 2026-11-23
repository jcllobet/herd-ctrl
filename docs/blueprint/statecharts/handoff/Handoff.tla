---- MODULE Handoff ----
EXTENDS Naturals, FiniteSets
CONSTANTS SingleClaim, CheckUsage, Fence, CheckOptIn, CheckCap, MaxHops, MaxStops, MaxOffers, Cap
Agents == {"A", "B"}
None == "none"
VARIABLES task, ctl, pausedBy, usage, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers,
          staleWrite, overSuccessor, takenAfterVeto, allows, taken, lowTaker, unwillingTaker
vars == <<task, ctl, pausedBy, usage, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers,
          staleWrite, overSuccessor, takenAfterVeto, allows, taken, lowTaker, unwillingTaker>>
sharing == <<allows, taken, lowTaker, unwillingTaker>>
ghosts == <<staleWrite, overSuccessor, takenAfterVeto>>

Init == /\ task = "working" /\ ctl = "A" /\ pausedBy = None
        /\ usage \in [Agents -> {"ok", "low", "out"}] /\ usage["A"] = "ok"
        /\ allows \in [Agents -> BOOLEAN]
        /\ epoch = 1 /\ myEpoch = [a \in Agents |-> IF a = "A" THEN 1 ELSE 0]
        /\ offers = {} /\ hops = 0 /\ stops = 0 /\ tries = 0 /\ vetoed = FALSE /\ takers = {}
        /\ staleWrite = FALSE /\ overSuccessor = FALSE /\ takenAfterVeto = FALSE
        /\ taken = [a \in Agents |-> 0] /\ lowTaker = FALSE /\ unwillingTaker = FALSE

Accepts(a) == IF Fence THEN (task = "working" /\ ctl = a /\ myEpoch[a] = epoch) ELSE myEpoch[a] > 0

Eligible(b) == /\ (CheckUsage => usage[b] = "ok")
               /\ (CheckOptIn => allows[b])
               /\ (CheckCap => taken[b] < Cap)

Pauses == /\ task' = "paused" /\ pausedBy' = ctl /\ ctl' = None
          /\ stops' = stops + 1 /\ takers' = {} /\ vetoed' = FALSE

ControllerRunsOut == /\ task = "working" /\ (stops < MaxStops \/ usage[ctl] = "out")
    /\ usage' = [usage EXCEPT ![ctl] = "out"]
    /\ Pauses
    /\ UNCHANGED <<epoch, myEpoch, offers, hops, tries, sharing>> /\ UNCHANGED ghosts

ControllerRunsLow == /\ task = "working" /\ usage[ctl] = "ok"
    /\ usage' = [usage EXCEPT ![ctl] = "low"]
    /\ UNCHANGED <<task, ctl, pausedBy, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers, sharing>>
    /\ UNCHANGED ghosts

ControllerChecksInAndHandsOver == /\ task = "working" /\ usage[ctl] = "low" /\ stops < MaxStops
    /\ Pauses
    /\ UNCHANGED <<usage, epoch, myEpoch, offers, hops, tries, sharing>> /\ UNCHANGED ghosts

UsageResets(a) == /\ usage[a] # "ok"
    /\ usage' = [usage EXCEPT ![a] = "ok"]
    /\ UNCHANGED <<task, ctl, pausedBy, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers, sharing>>
    /\ UNCHANGED ghosts

OtherWorkUsesItUp(a) == /\ usage[a] # "out" /\ a # ctl
    /\ usage' = [usage EXCEPT ![a] = IF usage[a] = "ok" THEN "low" ELSE "out"]
    /\ UNCHANGED <<task, ctl, pausedBy, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers, sharing>>
    /\ UNCHANGED ghosts

OwnerChangesTheirAllow(a) == /\ allows' = [allows EXCEPT ![a] = ~allows[a]]
    /\ UNCHANGED <<task, ctl, pausedBy, usage, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers>>
    /\ UNCHANGED <<taken, lowTaker, unwillingTaker>> /\ UNCHANGED ghosts

AgentWrites(a) == /\ myEpoch[a] > 0 /\ usage[a] # "out"
    /\ (IF Accepts(a)
          THEN /\ staleWrite' = (staleWrite \/ ctl # a \/ task # "working")
               /\ overSuccessor' = (overSuccessor \/ ctl \notin {a, None})
               /\ UNCHANGED myEpoch
          ELSE /\ myEpoch' = [myEpoch EXCEPT ![a] = 0]
               /\ UNCHANGED <<staleWrite, overSuccessor>>)
    /\ UNCHANGED <<task, ctl, pausedBy, usage, epoch, offers, hops, stops, tries, vetoed, takers, takenAfterVeto>>
    /\ UNCHANGED sharing

WatcherOffers(b) == /\ task = "paused" /\ ~vetoed /\ b # pausedBy
    /\ hops < MaxHops /\ tries < MaxOffers
    /\ Eligible(b)
    /\ task' = "offered" /\ tries' = tries + 1
    /\ offers' = (IF SingleClaim THEN {b} ELSE offers \cup {b})
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, hops, stops, vetoed, takers, sharing>> /\ UNCHANGED ghosts

OwnerVetoes == /\ task = "offered"
    /\ task' = "paused" /\ vetoed' = TRUE
    /\ offers' = (IF SingleClaim THEN {} ELSE offers)
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, hops, stops, tries, takers, sharing>> /\ UNCHANGED ghosts

OfferExpires == /\ task = "offered"
    /\ task' = "paused"
    /\ offers' = (IF SingleClaim THEN {} ELSE offers)
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, hops, stops, tries, vetoed, takers, sharing>>
    /\ UNCHANGED ghosts

Takes(a) == /\ task' = "working" /\ ctl' = a /\ epoch' = epoch + 1
    /\ myEpoch' = [myEpoch EXCEPT ![a] = epoch + 1]
    /\ pausedBy' = None /\ takers' = takers \cup {a}

PausedAgentResumes(a) == /\ task \in {"paused", "offered"} /\ pausedBy = a /\ usage[a] = "ok"
    /\ Takes(a)
    /\ offers' = (IF SingleClaim THEN {} ELSE offers)
    /\ UNCHANGED <<usage, hops, stops, tries, vetoed, sharing>> /\ UNCHANGED ghosts

SuccessorClaims(b) == /\ b \in offers
    /\ (SingleClaim => task = "offered")
    /\ Eligible(b)
    /\ Takes(b)
    /\ hops' = hops + 1 /\ offers' = offers \ {b}
    /\ takenAfterVeto' = (takenAfterVeto \/ vetoed)
    /\ taken' = [taken EXCEPT ![b] = taken[b] + 1]
    /\ lowTaker' = (lowTaker \/ usage[b] # "ok")
    /\ unwillingTaker' = (unwillingTaker \/ ~allows[b])
    /\ UNCHANGED <<usage, stops, tries, vetoed, staleWrite, overSuccessor, allows>>

ControllerFinishes == /\ task = "working" /\ usage[ctl] # "out"
    /\ task' = "done" /\ ctl' = None /\ myEpoch' = [myEpoch EXCEPT ![ctl] = 0]
    /\ UNCHANGED <<pausedBy, usage, epoch, offers, hops, stops, tries, vetoed, takers, sharing>> /\ UNCHANGED ghosts

ParkDeadline == /\ task = "paused"
    /\ task' = "back on the board"
    /\ UNCHANGED <<ctl, pausedBy, usage, epoch, myEpoch, offers, hops, stops, tries, vetoed, takers, sharing>>
    /\ UNCHANGED ghosts

Done == /\ task \in {"done", "back on the board"} /\ UNCHANGED vars

Next == \/ ControllerRunsOut \/ ControllerRunsLow \/ ControllerChecksInAndHandsOver
        \/ OwnerVetoes \/ OfferExpires \/ ControllerFinishes \/ ParkDeadline \/ Done
        \/ \E a \in Agents : \/ UsageResets(a) \/ OtherWorkUsesItUp(a) \/ AgentWrites(a) \/ OwnerChangesTheirAllow(a)
                             \/ WatcherOffers(a) \/ PausedAgentResumes(a) \/ SuccessorClaims(a)
Spec == Init /\ [][Next]_vars
        /\ WF_vars(ControllerFinishes) /\ WF_vars(ParkDeadline) /\ WF_vars(OfferExpires)
        /\ WF_vars(\E a \in Agents : UsageResets(a))

AtMostOneTakeoverPerPause == Cardinality(takers) <= 1
NoHandoffToAnAgentOutOfUsage == task = "working" => usage[ctl] # "out"
NoTakeoverByAnAgentRunningLow == ~lowTaker
NoTakeoverWithoutTheTakersAllow == ~unwillingTaker
NoMemberPastTheirTakeoverCap == \A a \in Agents : taken[a] <= Cap
NoWriteFromAFormerController == ~staleWrite
NoWriteOverTheSuccessor == ~overSuccessor
NoTakeoverAfterVeto == ~takenAfterVeto
OneControllerWhileWorking == (task = "working") <=> (ctl # None)
EveryPauseEnds == <>(task \in {"done", "back on the board"})
====
