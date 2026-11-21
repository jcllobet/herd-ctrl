# Mainline

TLC reached 101 states and 164 steps. The chart draws 12 states and 12 arrows.
The chart does not draw 16 steps that stay in one chart state.
The step plans an edit changes only one of Agent A and Agent B at a time.
The step edits changes only one of Agent A and Agent B at a time.
The step commits changes only one of Agent A and Agent B at a time.
The step pushes to main changes only one of Agent A and Agent B at a time.
The step the region frees up changes only one of Agent A and Agent B at a time.

## NoRebaseConflict breaks
The shortest path has 8 steps:
0. Agent A Planning, Agent B Planning
1. plans an edit: Agent A Planning, Agent B Holds the region
2. edits: Agent A Planning, Agent B Edited
3. commits: Agent A Planning, Agent B Committed, not on main
4. plans an edit: Agent A Holds the region, Agent B Committed, not on main
5. edits: Agent A Edited, Agent B Committed, not on main
6. commits: Agent A Committed, not on main, Agent B Committed, not on main
7. pushes to main: Agent A On main, Agent B Committed, not on main
8. pulls and rebases: Agent A On main, Agent B Committed, not on main

## Rules that hold
EditsOnlyUnderIntent, OneHolderPerRegion, NoDeadlock
