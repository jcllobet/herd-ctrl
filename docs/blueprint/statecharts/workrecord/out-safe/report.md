# WorkRecord

TLC reached 147 states and 282 steps. The chart draws 13 states and 25 arrows.
The chart does not draw 144 steps that stay in one chart state.
The step the agent stops: out of usage, closed or asleep changes Work and Region at the same time.
The step Jan's agent takes the task changes Work and Region at the same time.
The step the park deadline passes changes Work and Region at the same time.
The step Jesus's agent resumes changes Work and Region at the same time.
The step the agent pushes and finishes changes Work and Region at the same time.
The step Jan's agent pushes and finishes changes Work and Region at the same time.

## Rules that hold
NoSavedWorkLost, IntentFollowsTheTask, NoEditOverSavedWork, NoPushWithoutALiveClaim, NoDeadlock, EveryTaskEnds
