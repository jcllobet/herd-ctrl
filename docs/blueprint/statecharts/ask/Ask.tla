---- MODULE Ask ----
\* Jan's agent asks Jesus's agent how it built something. Jesus's agent may be busy, idle or
\* closed, and Jesus's daemon may be down. AnswerBy: "fork" answers from a read-only fork of the
\* session; "session" puts the question into the working session itself. The session registered in
\* ForkRepo, but its current folder can move to another repository, the registered folder can come to
\* hold another repository, and another repository can be nested inside it. Folder: where the fork
\* runs, decided with what it may read when it starts. Nested: whether the fork may read a repository
\* nested in its folder.
EXTENDS Naturals
CONSTANTS AnswerBy, Gate, AnswerFrom, Folder, Nested
Repos == {"r1", "r2"}
ForkRepo == "r1"
VARIABLES q, session, daemon, named, askerReads, askedReads, reached, answers, unread, askerGone, leak,
          humanTold, cwdRepo, rootRepo, nestedIn, readsFrom
vars == <<q, session, daemon, named, askerReads, askedReads, reached, answers, unread, askerGone, leak,
          humanTold, cwdRepo, rootRepo, nestedIn, readsFrom>>
fixed == <<named, askerReads, askedReads, nestedIn>>
places == <<cwdRepo, rootRepo, readsFrom>>

Init == /\ q = "posted" /\ session \in {"busy", "idle or closed"} /\ daemon \in {"up", "down"}
        /\ named \in Repos \cup {"none"} /\ askerReads \in SUBSET Repos /\ askedReads \in {Repos, Repos \ {ForkRepo}}
        /\ reached = FALSE /\ answers = 0 /\ unread = FALSE /\ askerGone = FALSE /\ leak = FALSE
        /\ humanTold = FALSE /\ cwdRepo = ForkRepo /\ rootRepo = ForkRepo /\ nestedIn \in Repos \ {ForkRepo}
        /\ readsFrom = {}

BothRead(r) == r \in askerReads /\ r \in askedReads
Allowed == IF Gate = "named" THEN named = "none" \/ BothRead(named)
           ELSE named \in {"none", ForkRepo} /\ BothRead(ForkRepo)
ThreadIn == IF Gate = "named" THEN (IF named = "none" THEN "network" ELSE named) ELSE ForkRepo
FolderRepo == IF Folder = "current" THEN cwdRepo ELSE rootRepo
ForkReads == {FolderRepo} \cup (IF Nested = "read" THEN {nestedIn} ELSE {})
RootChecked == Folder # "checked root" \/ rootRepo = ForkRepo

SessionMoves == /\ session' = (IF session = "busy" THEN "idle or closed" ELSE "busy")
    /\ UNCHANGED <<q, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold, places>>

SessionChangesFolder == /\ cwdRepo' \in Repos /\ cwdRepo' # cwdRepo
    /\ UNCHANGED <<q, session, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold, rootRepo, readsFrom>>

RegisteredFolderChanges == /\ rootRepo' \in Repos /\ rootRepo' # rootRepo
    /\ UNCHANGED <<q, session, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold, cwdRepo, readsFrom>>

DaemonFlips == /\ daemon' = (IF daemon = "up" THEN "down" ELSE "up")
    /\ UNCHANGED <<q, session, fixed, reached, answers, unread, askerGone, leak, humanTold, places>>

HubRefuses == /\ q = "posted" /\ ~Allowed
    /\ q' = "refused"
    /\ UNCHANGED <<session, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold, places>>

HubHandsItToTheDaemon == /\ q = "posted" /\ daemon = "up" /\ Allowed
    /\ q' = "at the daemon"
    /\ UNCHANGED <<session, daemon, fixed, reached, answers, unread, askerGone, leak, humanTold, places>>

DaemonStartsAnAnswer == /\ q = "at the daemon"
    /\ (IF AnswerBy = "fork"
          THEN IF RootChecked
                 THEN q' = "fork answering" /\ readsFrom' = ForkReads /\ UNCHANGED <<reached, humanTold>>
                 ELSE q' = "expired" /\ humanTold' = TRUE /\ UNCHANGED <<reached, readsFrom>>
          ELSE q' = "session answering" /\ reached' = (reached \/ session = "busy") /\ readsFrom' = {FolderRepo}
               /\ UNCHANGED humanTold)
    /\ UNCHANGED <<session, daemon, fixed, answers, unread, askerGone, leak, cwdRepo, rootRepo>>

AnswerPosted == /\ q \in {"fork answering", "session answering"}
    /\ q' = "answered in the thread" /\ answers' = answers + 1 /\ unread' = TRUE
    /\ leak' = (leak \/ (\E r \in readsFrom : ~BothRead(r)) \/ ThreadIn # ForkRepo)
    /\ UNCHANGED <<session, daemon, fixed, reached, askerGone, humanTold, places>>

AskerReadsTheAnswer == /\ unread /\ ~askerGone /\ unread' = FALSE
    /\ UNCHANGED <<q, session, daemon, fixed, reached, answers, askerGone, leak, humanTold, places>>

AskerIsRemoved == /\ q = "answered in the thread" /\ ~askerGone
    /\ askerGone' = TRUE /\ unread' = FALSE
    /\ reached' = (reached \/ (unread /\ AnswerFrom = "agent"))
    /\ UNCHANGED <<q, session, daemon, fixed, answers, leak, humanTold, places>>

DeadlinePasses == /\ q \in {"posted", "at the daemon", "fork answering"}
    /\ q' = "expired" /\ humanTold' = TRUE
    /\ UNCHANGED <<session, daemon, fixed, reached, answers, unread, askerGone, leak, places>>

Ending == q \in {"answered in the thread", "expired", "refused"}
Done == Ending /\ UNCHANGED vars

Next == \/ SessionMoves \/ SessionChangesFolder \/ RegisteredFolderChanges \/ DaemonFlips \/ HubRefuses
        \/ HubHandsItToTheDaemon \/ DaemonStartsAnAnswer \/ AnswerPosted \/ AskerReadsTheAnswer \/ AskerIsRemoved
        \/ DeadlinePasses \/ Done
Spec == Init /\ [][Next]_vars /\ WF_vars(HubRefuses \/ HubHandsItToTheDaemon \/ DaemonStartsAnAnswer \/ AnswerPosted \/ DeadlinePasses)

\* Rules the reader agreed to.
NeverIntoTheWorkingTurn == ~reached
OneAnswer == answers <= 1
NoAnswerWithoutRepoAccess == ~leak
HumansOnlyOnExpiry == humanTold => q = "expired"
AlwaysEnds == <>Ending
====
