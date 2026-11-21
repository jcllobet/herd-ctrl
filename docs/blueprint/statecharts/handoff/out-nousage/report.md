# Handoff

TLC reached 720 states, more than the chart budget of 500, so the chart draws only the bug paths: 4 states and 6 arrows.

## NoHandoffToAnAgentOutOfUsage breaks
The shortest path has 3 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of usage
2. the watcher offers it: Offered to Jan's agent, Jesus may veto
3. the offered agent claims it: Jan's agent holds it with no usage left

## EveryPauseEnds breaks
TLC's counterexample is in tlc-EveryPauseEnds.out. It has 11 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of usage
2. the watcher offers it: Offered to Jan's agent, Jesus may veto
3. its usage limit resets: Offered to Jan's agent, Jesus may veto
4. the paused agent resumes, usage back: Jesus's agent working
5. the controller runs out of usage: Paused, Jesus's agent out of usage
6. the watcher offers it: Offered to Jan's agent, Jesus may veto
7. the offered agent claims it: Jan's agent holds it with no usage left
8. its usage limit resets: Jan's agent holds it with no usage left
9. the former controller's write is refused: Jan's agent holds it with no usage left
10. other work uses up its usage: Jan's agent holds it with no usage left
11. its usage limit resets: Jan's agent holds it with no usage left
The run stays in "Jan's agent holds it with no usage left" forever.

## Rules that hold
AtMostOneTakeoverPerPause, NoWriteFromAFormerController, NoWriteOverTheSuccessor, NoTakeoverAfterVeto, OneControllerWhileWorking, NoDeadlock
