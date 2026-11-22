# Task

TLC reached 1,625 states, more than the chart budget of 500, so the chart draws only the bug paths: 2 states and 3 arrows.

## NoDeadlock breaks
The shortest path has 1 step:
0. Ready to claim
1. on Board: ready to canceled: Ready to claim

## NoWriteOnceBoardEndsTheClaim breaks
The shortest path has 3 steps:
0. Ready to claim
1. an agent claims it: Claimed, controller working
2. on Board: hub to ready: Claimed, controller working
3. a write lands after Board ended the claim: Claimed, controller working

## Rules that hold
NoWriteWithoutLiveClaim, SliceBounded, OneControllerWhileWorking, NoControllerWhenBlocked, PausedWorkCanBeResumed, OfferedToSomeoneElse, NoOfferAfterAVeto, NothingEndsInTheHubBeforeBoard
