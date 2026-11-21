# WorkRecord

TLC reached 87 states and 144 steps. The chart draws 10 states and 16 arrows.
The chart does not draw 54 steps that stay in one chart state.
The step the agent pushes and finishes changes Work and Region at the same time.

## IntentFollowsTheTask breaks
The shortest path has 1 step:
0. Work Jesus's agent working, nothing edited, Region Held by Jesus's agent
1. the agent stops: out of usage, closed or asleep: Work Paused, nothing edited, Region Held by Jesus's agent

## NoDeadlock breaks
The shortest path has 2 steps:
0. Work Jesus's agent working, nothing edited, Region Held by Jesus's agent
1. the agent stops: out of usage, closed or asleep: Work Paused, nothing edited, Region Held by Jesus's agent
2. Jan's agent takes the task: Work Jan's agent works from the record, Region Held by Jesus's agent

## EveryTaskEnds breaks
TLC's counterexample is in tlc-EveryTaskEnds.out. It has 4 steps:
0. Work Jesus's agent working, nothing edited, Region Held by Jesus's agent
1. the agent stops: out of usage, closed or asleep: Work Paused, nothing edited, Region Held by Jesus's agent
2. Jesus's agent resumes: Work Jesus's agent working, nothing edited, Region Held by Jesus's agent
3. the agent stops: out of usage, closed or asleep: Work Paused, nothing edited, Region Held by Jesus's agent
4. Jan's agent takes the task: Work Jan's agent works from the record, Region Held by Jesus's agent
The run stops in "Work Jan's agent works from the record, Region Held by Jesus's agent" forever.

## Rules that hold
NoSavedWorkLost, NoEditOverSavedWork
