# Task

TLC reached 27,348 states, more than the chart budget of 500, so the chart draws only the bug paths: 3 states and 3 arrows.

## NoWriteWithoutLiveClaim breaks
The shortest path has 3 steps:
0. Ready to claim
1. an agent claims it: Claimed, controller working
2. the controller stops: out of usage, closed, asleep or lease lapsed: Paused, work record posted
3. an agent with an old claim writes: Paused, work record posted

## Rules that hold
SliceBounded, OneControllerWhileWorking, NoControllerWhenBlocked, PausedWorkCanBeResumed, OfferedToSomeoneElse, NoOfferAfterAVeto, NoWriteOnceBoardEndsTheClaim, NothingEndsInTheHubBeforeBoard, NoAgentHearsOfAnUnacceptedSuggestion, NoTaskMovedByANonReader, NoDeadlock
