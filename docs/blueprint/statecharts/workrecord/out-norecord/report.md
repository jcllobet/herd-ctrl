# WorkRecord

TLC reached 141 states and 276 steps. The chart draws 13 states and 25 arrows.
The chart does not draw 138 steps that stay in one chart state.
The step the agent stops: out of usage, closed or asleep changes Work and Region at the same time.
The step Jan's agent takes the task changes Work and Region at the same time.
The step the park deadline passes changes Work and Region at the same time.
The step Jesus's agent resumes changes Work and Region at the same time.
The step the agent pushes and finishes changes Work and Region at the same time.
The step Jan's agent pushes and finishes changes Work and Region at the same time.

## NoSavedWorkLost breaks
The shortest path has 4 steps:
0. Work Jesus's agent working, nothing edited, Region Held by Jesus's agent
1. the agent edits a file: Work Jesus's agent edited, not yet saved, Region Held by Jesus's agent
2. the agent stops: out of usage, closed or asleep: Work Paused, edits saved in the record, Region Parked on the task
3. Jan's agent takes the task: Work Jan's agent works from the record, Region Held by Jan's agent
4. Jan's agent pushes and finishes: Work Finished, on main, Region Free

## Rules that hold
IntentFollowsTheTask, NoEditOverSavedWork, NoPushWithoutALiveClaim, NoDeadlock, EveryTaskEnds
