---- MODULE Ask ----
\* Jan's agent asks Jesus's agent how it built something. Jesus's agent may be busy, idle or
\* closed, and Jesus's daemon may be down. AnswerBy: "fork" answers from a read-only fork of the
\* session; "session" puts the question into the working session itself.
EXTENDS Naturals
CONSTANTS AnswerBy, Gate, AnswerFrom
Repos == {"r1", "r2"}
ForkRepo == "r1"
VARIABLES q, session, daemon, named, askerReads, askedReads, reached, answers, unread, askerGone, leak,
          humanTold
vars == <<q, session, daemon, named, askerReads, askedReads, reached, answers, unread, askerGone, leak,
          humanTold>>
fixed == <<named, askerReads, askedReads>>

Init == /\ q = "posted" /\ session \in {"busy", "idle or closed"} /\ daemon \in {"up", "down"}
        /\ named \in Repos \cup {"none"} /\ askerReads \in SUBSET Repos /\ askedReads \in {Repos, Repos \ {ForkRepo}}
        /\ reached = FALSE /\ answers = 0 /\ unread = FALSE /\ askerGone = FALSE /\ leak = FALSE
        /\ humanTold = FALSE

BothRead(r) == r \in askerReads /\ r \in askedReads
Allowed == IF Gate = "named" THEN named = "none" \/ BothRead(named)
           ELSE named \in {"none", ForkRepo} /\ BothRead(ForkRepo)
ThreadIn == IF Gate = "named" THEN (IF named = "none" THEN "network" ELSE named) ELSE ForkRepo

SessionMoves == /\ session' = (IF session = "busy" THEN "idle or closed" ELSE "busy")
    /\ UNCHANGED <<q, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold>>

DaemonFlips == /\ daemon' = (IF daemon = "up" THEN "down" ELSE "up")
    /\ UNCHANGED <<q, session, fixed, reached, answers, unread, askerGone, leak, humanTold>>

HubRefuses == /\ q = "posted" /\ ~Allowed
    /\ q' = "refused"
    /\ UNCHANGED <<session, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold>>

HubHandsItToTheDaemon == /\ q = "posted" /\ daemon = "up" /\ Allowed
    /\ q' = "at the daemon"
    /\ UNCHANGED <<session, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold>>

DaemonStartsAnAnswer == /\ q = "at the daemon"
    /\ (IF AnswerBy = "fork"
          THEN q' = "fork answering" /\ UNCHANGED reached
          ELSE q' = "session answering" /\ reached' = (reached \/ session = "busy"))
    /\ UNCHANGED <<session, daemon, fixed, answers, unread, askerGone, leak, humanTold>>

AnswerPosted == /\ q \in {"fork answering", "session answering"}
    /\ q' = "answered in the thread" /\ answers' = answers + 1 /\ unread' = TRUE
    /\ leak' = (leak \/ ~BothRead(ForkRepo) \/ ThreadIn # ForkRepo)
    /\ UNCHANGED <<session, daemon, fixed, reached, askerGone, humanTold>>

AskerReadsTheAnswer == /\ unread /\ ~askerGone /\ unread' = FALSE
    /\ UNCHANGED <<q, session, daemon, fixed, reached, answers, askerGone, leak, humanTold>>

AskerIsRemoved == /\ q = "answered in the thread" /\ ~askerGone
    /\ askerGone' = TRUE /\ unread' = FALSE
    /\ reached' = (reached \/ (unread /\ AnswerFrom = "agent"))
    /\ UNCHANGED <<q, session, daemon, fixed, answers, leak, humanTold>>

DeadlinePasses == /\ q \in {"posted", "at the daemon", "fork answering"}
    /\ q' = "expired" /\ humanTold' = TRUE
    /\ UNCHANGED <<session, daemon, fixed, reached, answers, unread, askerGone, leak>>

Ending == q \in {"answered in the thread", "expired", "refused"}
Done == Ending /\ UNCHANGED vars

Next == \/ SessionMoves \/ DaemonFlips \/ HubRefuses \/ HubHandsItToTheDaemon \/ DaemonStartsAnAnswer
        \/ AnswerPosted \/ AskerReadsTheAnswer \/ AskerIsRemoved \/ DeadlinePasses \/ Done
Spec == Init /\ [][Next]_vars /\ WF_vars(HubRefuses \/ HubHandsItToTheDaemon \/ DaemonStartsAnAnswer \/ AnswerPosted \/ DeadlinePasses)

\* Rules the reader agreed to.
NeverIntoTheWorkingTurn == ~reached
OneAnswer == answers <= 1
NoAnswerWithoutRepoAccess == ~leak
HumansOnlyOnExpiry == humanTold => q = "expired"
AlwaysEnds == <>Ending
====
