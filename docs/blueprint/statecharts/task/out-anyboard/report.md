# Task

TLC reached 34,560 states, more than the chart budget of 500, so the chart draws only the bug paths: 5 states and 5 arrows.

## NoTaskMovedByANonReader breaks
The shortest path has 2 steps:
0. Ready to claim
1. on Board, someone who cannot read the repository: ready to other: Ready to claim
2. the hub follows a change by someone who cannot read the repository: taken: Held on Board by a client outside Pastor, moved by someone who cannot read the repository

## NoAgentHearsOfAnUnacceptedSuggestion breaks
The shortest path has 5 steps:
0. Suggested by a member who cannot read the repository
1. the hub's Board claim lapses: Suggested by a member who cannot read the repository
2. on Board, a developer: ready to other: Suggested by a member who cannot read the repository
3. on Board, someone who cannot read the repository: other to ready: Suggested by a member who cannot read the repository
4. the hub follows a change by someone who cannot read the repository: ready: Ready to claim, moved by someone who cannot read the repository
5. an agent claims a suggestion nobody accepted: Claimed, controller working, an agent heard of it before a developer accepted it, moved by someone who cannot read the repository

## Rules that hold
NoWriteWithoutLiveClaim, SliceBounded, OneControllerWhileWorking, NoControllerWhenBlocked, PausedWorkCanBeResumed, OfferedToSomeoneElse, NoOfferAfterAVeto, NoWriteOnceBoardEndsTheClaim, NothingEndsInTheHubBeforeBoard, NoDeadlock
