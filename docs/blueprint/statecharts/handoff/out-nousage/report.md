# Handoff

TLC reached 24,864 states, more than the chart budget of 500, so the chart draws only the bug paths: 5 states and 9 arrows.

## NoHandoffToAnAgentOutOfUsage breaks
The shortest path has 3 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. the watcher offers it: Offered to Jan's agent, Jesus may veto
3. the offered agent claims it: Jan's agent holds it with no usage left, taken by an agent low on usage

## NoTakeoverByAnAgentRunningLow breaks
The shortest path has 3 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. the watcher offers it: Offered to Jan's agent, Jesus may veto
3. the offered agent claims it: Jan's agent working, taken by an agent low on usage

## EveryPauseEnds breaks
TLC's counterexample is in tlc-EveryPauseEnds.out. It has 15 steps:
0. Jesus's agent working
1. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
2. its usage limit resets: Paused, Jesus's agent out of or low on usage
3. the watcher offers it: Offered to Jan's agent, Jesus may veto
4. the paused agent resumes, usage back: Jesus's agent working
5. the controller runs out of usage: Paused, Jesus's agent out of or low on usage
6. the watcher offers it: Offered to Jan's agent, Jesus may veto
7. its usage limit resets: Offered to Jan's agent, Jesus may veto
8. the paused agent resumes, usage back: Jesus's agent working
9. its usage runs low: Jesus's agent working
10. the controller is low on usage: it checks in and pauses: Paused, Jesus's agent out of or low on usage
11. the former controller's write is refused: Paused, Jesus's agent out of or low on usage
12. the watcher offers it: Offered to Jan's agent, Jesus may veto
13. the offered agent claims it: Jan's agent holds it with no usage left, taken by an agent low on usage
14. its usage limit resets: Jan's agent holds it with no usage left, taken by an agent low on usage
15. other work uses its usage: Jan's agent holds it with no usage left, taken by an agent low on usage
The run stays in "Jan's agent holds it with no usage left, taken by an agent low on usage" forever.

## Rules that hold
AtMostOneTakeoverPerPause, NoTakeoverWithoutTheTakersAllow, NoMemberPastTheirTakeoverCap, NoWriteFromAFormerController, NoWriteOverTheSuccessor, NoTakeoverAfterVeto, OneControllerWhileWorking, NoDeadlock
