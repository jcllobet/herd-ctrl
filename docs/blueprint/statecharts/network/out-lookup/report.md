# Network

TLC reached 216 states and 1356 steps. The chart draws 16 states and 21 arrows.
The chart does not draw 516 steps that stay in one chart state.

## OwnRoutesStayInTheirRepository breaks
The shortest path has 1 step:
0. Jan outside, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
1. an agent's own route loads a resource by id: Jan outside, Message none in flight, Stream no stream, Calls every agent call checked, Lookups an agent bound to alpha loaded a resource of beta by id

## Rules that hold
OnlyMembersReachAgents, OnlyReadersSeeRepositoryEvents, OutsidersNeverJoin, AgentsOnlyUnderMembers, BoundAgentsReachNothingUnread, NoDeadlock
