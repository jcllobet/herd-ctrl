# Network

TLC reached 32 states and 68 steps. The chart draws 9 states and 14 arrows.
The chart does not draw 14 steps that stay in one chart state.

## OnlyMembersReachAgents breaks
The shortest path has 6 steps:
0. Jan outside, Message none in flight
1. Jesus invites Jan: Jan invited, Message none in flight
2. Jan joins: Jan member, Message none in flight
3. registers an agent: Jan member with an agent, Message none in flight
4. an agent sends: Jan member with an agent, Message from jan in flight
5. Jan is removed: Jan removed, Message from jan in flight
6. the hub delivers it: Jan removed, Message a non-member's message was delivered

## Rules that hold
OutsidersNeverJoin, AgentsOnlyUnderMembers, NoDeadlock
