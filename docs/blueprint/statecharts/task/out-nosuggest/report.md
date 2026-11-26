# Task

TLC reached 22,022 states, more than the chart budget of 500, so the chart draws only the bug paths: 2 states and 1 arrows.

## NoAgentHearsOfAnUnacceptedSuggestion breaks
The shortest path has 1 step:
0. Ready to claim
1. an agent claims a suggestion nobody accepted: Claimed, controller working, an agent heard of it before a developer accepted it

## Rules that hold
NoWriteWithoutLiveClaim, SliceBounded, OneControllerWhileWorking, NoControllerWhenBlocked, PausedWorkCanBeResumed, OfferedToSomeoneElse, NoOfferAfterAVeto, NoWriteOnceBoardEndsTheClaim, NothingEndsInTheHubBeforeBoard, NoTaskMovedByANonReader, NoDeadlock
