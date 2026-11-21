# Wake

TLC reached 148 states and 400 steps. The chart draws 8 states and 10 arrows.
The chart does not draw 244 steps that stay in one chart state.
The step the daemon delivers changes Wake and Session at the same time.

## Rules that hold
AtMostOneClaim, NeverStartsATurnInABusySession, NoClaimAfterTheOwnerWasToldItExpired, NoDeadlock, WorkEndsClaimedOrReported
