# Handoff

TLC reached 20,424 states, more than the chart budget of 500, so the chart draws only the bug paths: 4 states and 3 arrows.

## NoTakeoverWithoutTheTakersAllow breaks
The shortest path has 3 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. the watcher offers it: Offered to Jan's agent, Jesus may veto
3. the offered agent claims it: Jan's agent working, taken by an agent whose owner did not allow it

## Rules that hold
AtMostOneTakeoverPerPause, NoHandoffToAnAgentOutOfUsage, NoTakeoverByAnAgentRunningLow, NoMemberPastTheirTakeoverCap, NoWriteFromAFormerController, NoWriteOverTheSuccessor, NoTakeoverAfterVeto, OneControllerWhileWorking, NoDeadlock, EveryPauseEnds
