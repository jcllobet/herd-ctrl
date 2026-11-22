# Network

TLC reached 160 states and 944 steps. The chart draws 16 states and 20 arrows.
The chart does not draw 425 steps that stay in one chart state.

## OnlyReadersSeeRepositoryEvents breaks
The shortest path has 6 steps:
0. Jan outside, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
1. Jesus invites Jan: Jan invited, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
2. Jan joins: Jan member, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
3. Jan's access changes: Jan member, reads the repository, Message none in flight, Stream no stream, Calls every agent call checked, Lookups every lookup stays in the agent's repository
4. Jan opens an event stream: Jan member, reads the repository, Message none in flight, Stream Jan's stream is open, Calls every agent call checked, Lookups every lookup stays in the agent's repository
5. Jan is removed: Jan removed, Message none in flight, Stream Jan's stream is open, Calls every agent call checked, Lookups every lookup stays in the agent's repository
6. the stream sends a repository event: Jan removed, Message none in flight, Stream Jan's stream carried an event he may not read, Calls every agent call checked, Lookups every lookup stays in the agent's repository

## Rules that hold
OnlyMembersReachAgents, OutsidersNeverJoin, AgentsOnlyUnderMembers, BoundAgentsReachNothingUnread, OwnRoutesStayInTheirRepository, NoDeadlock
