# Wake

TLC reached 148 states and 400 steps. The chart draws 8 states and 11 arrows.
The chart does not draw 224 steps that stay in one chart state.
The step the daemon delivers changes Wake and Session at the same time.

## NoClaimAfterTheOwnerWasToldItExpired breaks
The shortest path has 3 steps:
0. Wake Wake queued on the server, Session Session closed
1. the daemon delivers: Wake Handed to the session, Session Turn running
2. the deadline passes: Wake Expired, owner told, Session Turn running
3. the turn claims the wake: Wake Claimed by one turn, Session Turn running

## AtMostOneClaim breaks
The shortest path has 6 steps:
0. Wake Wake queued on the server, Session Session closed
1. the daemon delivers: Wake Handed to the session, Session Turn running
2. the turn ends: Wake Handed to the session, Session Idle
3. the watcher redelivers: Wake Wake queued on the server, Session Idle
4. the daemon delivers: Wake Handed to the session, Session Turn running
5. the turn claims the wake: Wake Claimed by one turn, Session Turn running
6. the turn claims the wake: Wake Claimed by one turn, Session Turn running

## Rules that hold
NeverStartsATurnInABusySession, NoDeadlock, WorkEndsClaimedOrReported
