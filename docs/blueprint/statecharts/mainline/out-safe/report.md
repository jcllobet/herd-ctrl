# Mainline

TLC reached 95 states and 144 steps. The chart draws 12 states and 12 arrows.
The chart does not draw 12 steps that stay in one chart state.
The step plans an edit changes only one of Agent A and Agent B at a time.
The step edits changes only one of Agent A and Agent B at a time.
The step commits changes only one of Agent A and Agent B at a time.
The step pushes to main changes only one of Agent A and Agent B at a time.
The step the region frees up changes only one of Agent A and Agent B at a time.

## Rules that hold
NoRebaseConflict, EditsOnlyUnderIntent, OneHolderPerRegion, NoDeadlock
