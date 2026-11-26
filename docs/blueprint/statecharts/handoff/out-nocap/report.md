# Handoff

TLC reached 13,380 states, more than the chart budget of 500, so the chart draws only the bug paths: 7 states and 8 arrows.

## NoMemberPastTheirTakeoverCap breaks
The shortest path has 11 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. its usage limit resets: Paused, Jesus's agent out of or low on usage
3. the watcher offers it: Offered to Jan's agent, Jesus may veto
4. the offered agent claims it: Jan's agent working
5. the controller runs out of usage: Paused, Jan's agent out of or low on usage
6. the watcher offers it: Offered to Jesus's agent, Jan may veto
7. the offered agent claims it: Jesus's agent working
8. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
9. its usage limit resets: Paused, Jesus's agent out of or low on usage
10. the watcher offers it: Offered to Jan's agent, Jesus may veto
11. the offered agent claims it: Jan's agent working, a member took over past their cap

## Rules that hold
AtMostOneTakeoverPerPause, NoHandoffToAnAgentOutOfUsage, NoTakeoverByAnAgentRunningLow, NoTakeoverWithoutTheTakersAllow, NoWriteFromAFormerController, NoWriteOverTheSuccessor, NoTakeoverAfterVeto, OneControllerWhileWorking, NoDeadlock, EveryPauseEnds
