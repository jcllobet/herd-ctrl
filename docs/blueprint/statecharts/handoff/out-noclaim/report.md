# Handoff

TLC reached 50,568 states, more than the chart budget of 500, so the chart draws only the bug paths: 6 states and 7 arrows.

## NoTakeoverAfterVeto breaks
The shortest path has 4 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. the watcher offers it: Offered to Jan's agent, Jesus may veto
3. the paused agent's owner vetoes: Paused, Jesus vetoed the handoff
4. the offered agent claims it: Jan's agent working, taken after a veto

## AtMostOneTakeoverPerPause breaks
The shortest path has 5 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. its usage limit resets: Paused, Jesus's agent out of or low on usage
3. the watcher offers it: Offered to Jan's agent, Jesus may veto
4. the paused agent resumes, usage back: Jesus's agent working
5. the offered agent claims it: Jan's agent working, two agents took it

## Rules that hold
NoHandoffToAnAgentOutOfUsage, NoTakeoverByAnAgentRunningLow, NoTakeoverWithoutTheTakersAllow, NoMemberPastTheirTakeoverCap, NoWriteFromAFormerController, NoWriteOverTheSuccessor, OneControllerWhileWorking, NoDeadlock, EveryPauseEnds
