# Network

TLC reached 126 states and 685 steps. The chart draws 15 states and 22 arrows.
The chart does not draw 315 steps that stay in one chart state.

## OnlyMembersReachAgents breaks
The shortest path has 7 steps:
0. Jan outside, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
1. Jesus invites Jan: Jan invited, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
2. Jan joins: Jan member, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
3. Jan's access changes: Jan member, reads the repository, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
4. registers an agent: Jan member with an agent, reads the repository, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
5. an agent sends: Jan member with an agent, reads the repository, Message from jan in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
6. Jan is removed: Jan removed, Message from jan in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
7. the hub delivers it: Jan removed, Message a non-member's message was delivered, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository

## Rules that hold
OnlyReadersSeeRepositoryEvents, OutsidersNeverJoin, AgentsOnlyUnderMembers, BoundAgentsReachNothingUnread, OwnRoutesStayInTheirRepository, NoDeadlock
