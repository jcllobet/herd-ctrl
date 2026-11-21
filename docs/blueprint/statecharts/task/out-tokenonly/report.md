# Task

TLC reached 415 states and 1204 steps. The chart draws 8 states and 19 arrows.
The chart does not draw 329 steps that stay in one chart state.
The view hides 152 steps, so the chart does not draw them.

## NoWriteWithoutLiveClaim breaks
The shortest path has 3 steps:
0. Ready to claim
1. an agent claims it: Claimed, controller working
2. the controller finishes: Completed
3. an agent with an old claim writes: Completed

## Rules that hold
SliceBounded, OneControllerWhileWorking, NoControllerWhenBlocked, PausedWorkCanBeResumed, OfferedToSomeoneElse, NoOfferAfterAVeto, NoDeadlock
