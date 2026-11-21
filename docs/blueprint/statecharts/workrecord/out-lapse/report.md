# WorkRecord

TLC reached 213 states and 448 steps. The chart draws 12 states and 24 arrows.
The chart does not draw 244 steps that stay in one chart state.
The step the agent stops: out of usage, closed or asleep changes Work and Region at the same time.
The step Jan's agent takes the task changes Work and Region at the same time.
The step Jesus's agent resumes changes Work and Region at the same time.
The step the agent pushes and finishes changes Work and Region at the same time.
The step Jan's agent pushes and finishes changes Work and Region at the same time.

## NoEditOverSavedWork breaks
The shortest path has 4 steps:
0. Work Jesus's agent working, nothing edited, Region Held by Jesus's agent
1. the agent edits a file: Work Jesus's agent edited, not yet saved, Region Held by Jesus's agent
2. the agent stops: out of usage, closed or asleep: Work Paused, newest edits only on the laptop, Region Free
3. the daemon saves the edits off the laptop: Work Paused, edits saved in the record, Region Free
4. another task's agent edits the region: Work Paused, edits saved in the record, Region Free

## Rules that hold
NoSavedWorkLost, IntentFollowsTheTask, NoDeadlock, EveryTaskEnds
