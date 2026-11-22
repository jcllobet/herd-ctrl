# Network

TLC reached 204 states and 1198 steps. The chart draws 16 states and 21 arrows.
The chart does not draw 484 steps that stay in one chart state.

## BoundAgentsReachNothingUnread breaks
The shortest path has 6 steps:
0. Jan outside, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
1. Jesus invites Jan: Jan invited, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
2. Jan joins: Jan member, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
3. Jan's access changes: Jan member, reads the repository, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
4. registers an agent: Jan member with an agent, reads the repository, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
5. Jan's access changes: Jan member with an agent, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
6. an agent calls a hub route: Jan member with an agent, Message none in flight, Stream no stream, Calls an agent reached the hub about a repository its owner cannot read, Lookups every lookup stays in the agent's repository

## Rules that hold
OnlyMembersReachAgents, OnlyReadersSeeRepositoryEvents, OutsidersNeverJoin, AgentsOnlyUnderMembers, OwnRoutesStayInTheirRepository, NoDeadlock
