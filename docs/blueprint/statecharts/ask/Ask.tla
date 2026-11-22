---- MODULE Ask ----
\* Jan's agent asks Jesus's agent how it built something. Jesus's agent may be busy, idle or
\* closed, and Jesus's daemon may be down. AnswerBy: "fork" answers from a read-only fork of the
\* session; "session" puts the question into the working session itself.
EXTENDS Naturals
CONSTANTS AnswerBy
VARIABLES q, session, daemon, canRead, intoWorkingTurn, answers, humanTold
vars == <<q, session, daemon, canRead, intoWorkingTurn, answers, humanTold>>

Init == /\ q = "posted" /\ session \in {"busy", "idle", "closed"} /\ daemon \in {"up", "down"}
        /\ canRead \in BOOLEAN /\ intoWorkingTurn = FALSE /\ answers = 0 /\ humanTold = FALSE

SessionMoves == /\ \E s \in {"busy", "idle", "closed"} : s # session /\ session' = s
    /\ UNCHANGED <<q, daemon, canRead, intoWorkingTurn, answers, humanTold>>

DaemonFlips == /\ daemon' = (IF daemon = "up" THEN "down" ELSE "up")
    /\ UNCHANGED <<q, session, canRead, intoWorkingTurn, answers, humanTold>>

HubRefuses == /\ q = "posted" /\ ~canRead
    /\ q' = "refused: asker cannot read the repo"
    /\ UNCHANGED <<session, daemon, canRead, intoWorkingTurn, answers, humanTold>>

HubHandsItToTheDaemon == /\ q = "posted" /\ daemon = "up" /\ canRead
    /\ q' = "at the daemon"
    /\ UNCHANGED <<session, daemon, canRead, intoWorkingTurn, answers, humanTold>>

DaemonStartsAnAnswer == /\ q = "at the daemon"
    /\ (IF AnswerBy = "fork"
          THEN q' = "fork answering" /\ UNCHANGED intoWorkingTurn
          ELSE q' = "session answering" /\ intoWorkingTurn' = (intoWorkingTurn \/ session = "busy"))
    /\ UNCHANGED <<session, daemon, canRead, answers, humanTold>>

AnswerPosted == /\ q \in {"fork answering", "session answering"}
    /\ q' = "answered in the thread" /\ answers' = answers + 1
    /\ UNCHANGED <<session, daemon, canRead, intoWorkingTurn, humanTold>>

DeadlinePasses == /\ q \in {"posted", "at the daemon", "fork answering"}
    /\ q' = "expired" /\ humanTold' = TRUE
    /\ UNCHANGED <<session, daemon, canRead, intoWorkingTurn, answers>>

Done == /\ q \in {"answered in the thread", "expired", "refused: asker cannot read the repo"}
        /\ UNCHANGED vars

Next == \/ SessionMoves \/ DaemonFlips \/ HubRefuses \/ HubHandsItToTheDaemon \/ DaemonStartsAnAnswer
        \/ AnswerPosted \/ DeadlinePasses \/ Done
Ending == q \in {"answered in the thread", "expired", "refused: asker cannot read the repo"}
Spec == Init /\ [][Next]_vars /\ WF_vars(HubRefuses \/ HubHandsItToTheDaemon \/ DaemonStartsAnAnswer \/ AnswerPosted \/ DeadlinePasses)

\* Rules the reader agreed to.
NeverIntoTheWorkingTurn == ~intoWorkingTurn
OneAnswer == answers <= 1
NoAnswerWithoutRepoAccess == answers > 0 => canRead
HumansOnlyOnExpiry == humanTold => q = "expired"
AlwaysEnds == <>Ending
====
