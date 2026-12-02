---- MODULE Wake ----
\* Work is addressed to one agent. The watcher on the server (Jan's shepherd) keeps a durable
\* wake and redelivers it while unclaimed. The daemon on the owner's laptop delivers it into the
\* agent's session through the harness: Claude Code (rewake hook, or resume when closed) or
\* T3 Code (t3 thread send; a busy thread queues it, a stopped T3 server refuses it).
\* ClaimByWakeId: a turn must claim the wake by its id, so a duplicate delivery cannot start work twice.
EXTENDS Naturals
CONSTANTS ClaimByWakeId, MaxDeliveries
VARIABLES harness, session, daemon, wake, deliveries, pending, carrying, claims, startedWhileBusy, toldExpired
vars == <<harness, session, daemon, wake, deliveries, pending, carrying, claims, startedWhileBusy, toldExpired>>

Init == /\ harness \in {"claude-code", "t3"} /\ session \in {"idle", "busy", "closed"}
        /\ daemon \in {"up", "down"} /\ wake = "queued" /\ deliveries = 0
        /\ pending = 0 /\ carrying = 0 /\ claims = 0 /\ startedWhileBusy = FALSE /\ toldExpired = FALSE

StartTurn == /\ startedWhileBusy' = (startedWhileBusy \/ session = "busy")
             /\ session' = "busy" /\ carrying' = carrying + 1

DaemonDelivers == /\ wake = "queued" /\ daemon = "up" /\ deliveries < MaxDeliveries
    /\ ~(harness = "t3" /\ session = "closed")
    /\ deliveries' = deliveries + 1 /\ wake' = "handed to the session"
    /\ (IF session = "busy"
          THEN pending' = pending + 1 /\ UNCHANGED <<session, carrying, startedWhileBusy>>
          ELSE StartTurn /\ UNCHANGED pending)
    /\ UNCHANGED <<harness, daemon, claims, toldExpired>>

T3RefusesWhileStopped == /\ wake = "queued" /\ daemon = "up" /\ harness = "t3" /\ session = "closed"
    /\ session' = "idle"
    /\ UNCHANGED <<harness, daemon, wake, deliveries, pending, carrying, claims, startedWhileBusy, toldExpired>>

TurnEnds == /\ session = "busy"
    /\ (IF pending > 0
          THEN pending' = pending - 1 /\ carrying' = carrying + 1 /\ UNCHANGED <<session, startedWhileBusy>>
          ELSE session' = "idle" /\ UNCHANGED <<pending, carrying, startedWhileBusy>>)
    /\ UNCHANGED <<harness, daemon, wake, deliveries, claims, toldExpired>>

TurnClaims == /\ carrying > 0
    /\ carrying' = carrying - 1
    /\ (IF ClaimByWakeId
          THEN (IF wake \in {"queued", "handed to the session"} THEN wake' = "claimed" /\ claims' = claims + 1 ELSE UNCHANGED <<wake, claims>>)
          ELSE wake' = "claimed" /\ claims' = claims + 1)
    /\ UNCHANGED <<harness, session, daemon, deliveries, pending, startedWhileBusy, toldExpired>>

WatcherRedelivers == /\ wake = "handed to the session" /\ deliveries < MaxDeliveries
    /\ wake' = "queued"
    /\ UNCHANGED <<harness, session, daemon, deliveries, pending, carrying, claims, startedWhileBusy, toldExpired>>

DaemonFlips == /\ daemon' = (IF daemon = "up" THEN "down" ELSE "up")
    /\ UNCHANGED <<harness, session, wake, deliveries, pending, carrying, claims, startedWhileBusy, toldExpired>>

WakeExpires == /\ wake \in {"queued", "handed to the session"}
    /\ wake' = "expired, owner told" /\ toldExpired' = TRUE
    /\ UNCHANGED <<harness, session, daemon, deliveries, pending, carrying, claims, startedWhileBusy>>

Done == /\ wake \in {"claimed", "expired, owner told"} /\ carrying = 0 /\ pending = 0 /\ session # "busy"
        /\ UNCHANGED vars

Next == \/ DaemonDelivers \/ T3RefusesWhileStopped \/ TurnEnds \/ TurnClaims
        \/ WatcherRedelivers \/ DaemonFlips \/ WakeExpires \/ Done
Spec == Init /\ [][Next]_vars
        /\ WF_vars(DaemonDelivers \/ T3RefusesWhileStopped \/ TurnEnds \/ TurnClaims \/ WakeExpires)
        /\ WF_vars(daemon = "down" /\ DaemonFlips)

\* Rules the reader agreed to.
AtMostOneClaim == claims <= 1
NeverStartsATurnInABusySession == ~startedWhileBusy
NoClaimAfterTheOwnerWasToldItExpired == toldExpired => wake # "claimed"
WorkEndsClaimedOrReported == <>(wake \in {"claimed", "expired, owner told"})
====
