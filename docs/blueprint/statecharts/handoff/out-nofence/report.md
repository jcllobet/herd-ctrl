# Handoff

TLC reached 15,972 states, more than the chart budget of 500, so the chart draws only the bug paths: 6 states and 6 arrows.

## NoWriteFromAFormerController breaks
The shortest path has 3 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. its usage limit resets: Paused, Jesus's agent out of or low on usage
3. the former controller comes back and writes: Paused, Jesus's agent out of or low on usage, a former controller wrote

## NoWriteOverTheSuccessor breaks
The shortest path has 5 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. its usage limit resets: Paused, Jesus's agent out of or low on usage
3. the watcher offers it: Offered to Jan's agent, Jesus may veto
4. the offered agent claims it: Jan's agent working
5. the former controller comes back and writes over the new one: Jan's agent working, the former controller wrote over it

## Rules that hold
AtMostOneTakeoverPerPause, NoHandoffToAnAgentOutOfUsage, NoTakeoverByAnAgentRunningLow, NoTakeoverWithoutTheTakersAllow, NoMemberPastTheirTakeoverCap, NoTakeoverAfterVeto, OneControllerWhileWorking, NoDeadlock, EveryPauseEnds
