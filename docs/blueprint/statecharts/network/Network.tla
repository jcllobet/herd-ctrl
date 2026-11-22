---- MODULE Network ----
EXTENDS Naturals
CONSTANTS CheckAt, StreamCheck, Gate, Lookup
People == {"jesus", "jan", "eve"}
Repos == {"alpha", "beta"}
VARIABLES member, agent, membership, inflight, badDelivery, reads, streaming, leak, stray, crossed
vars == <<member, agent, membership, inflight, badDelivery, reads, streaming, leak, stray, crossed>>
Cardinality(S) == IF S = {} THEN 0 ELSE 1

Init == /\ member = [p \in People |-> IF p = "jesus" THEN "member" ELSE "outside"]
        /\ agent = [p \in People |-> p = "jesus"]
        /\ membership = [p \in People |-> IF p = "jesus" THEN 1 ELSE 0]
        /\ inflight = {} /\ badDelivery = FALSE
        /\ reads = [p \in People |-> p = "jesus"]
        /\ streaming = {} /\ leak = FALSE /\ stray = FALSE /\ crossed = FALSE

Readable(p) == member[p] = "member" /\ reads[p]

MemberInvites(p, q) == /\ member[p] = "member" /\ member[q] \in {"outside", "removed"} /\ q # "eve"
    /\ membership[q] < 2
    /\ member' = [member EXCEPT ![q] = "invited"]
    /\ UNCHANGED <<agent, membership, inflight, badDelivery, reads, streaming, leak, stray, crossed>>

InviteeJoins(q) == /\ member[q] = "invited"
    /\ member' = [member EXCEPT ![q] = "member"] /\ membership' = [membership EXCEPT ![q] = membership[q] + 1]
    /\ UNCHANGED <<agent, inflight, badDelivery, reads, streaming, leak, stray, crossed>>

AccessChanges(q) == /\ member[q] = "member" /\ q # "jesus"
    /\ reads' = [reads EXCEPT ![q] = ~reads[q]]
    /\ UNCHANGED <<member, agent, membership, inflight, badDelivery, streaming, leak, stray, crossed>>

MemberRegistersAgent(p) == /\ Readable(p) /\ ~agent[p]
    /\ agent' = [agent EXCEPT ![p] = TRUE]
    /\ UNCHANGED <<member, membership, inflight, badDelivery, reads, streaming, leak, stray, crossed>>

AgentSends(p, q) == /\ p # q /\ agent[p] /\ agent[q] /\ Cardinality(inflight) < 1
    /\ (CheckAt = "delivery" \/ (Readable(p) /\ Readable(q)))
    /\ inflight' = inflight \cup {<<p, q, membership[p]>>}
    /\ UNCHANGED <<member, agent, membership, badDelivery, reads, streaming, leak, stray, crossed>>

OutsiderSends(q) == /\ agent[q] /\ Cardinality(inflight) < 1
    /\ CheckAt = "delivery"
    /\ inflight' = inflight \cup {<<"eve", q, membership["eve"]>>}
    /\ UNCHANGED <<member, agent, membership, badDelivery, reads, streaming, leak, stray, crossed>>

Fresh(m) == Readable(m[1]) /\ agent[m[1]] /\ m[3] = membership[m[1]] /\ Readable(m[2])

HubDelivers(m) == /\ m \in inflight
    /\ inflight' = inflight \ {m}
    /\ (IF CheckAt = "send" \/ Fresh(m)
          THEN badDelivery' = (badDelivery \/ ~Fresh(m))
          ELSE UNCHANGED badDelivery)
    /\ UNCHANGED <<member, agent, membership, reads, streaming, leak, stray, crossed>>

MemberRemoved(p) == /\ member[p] = "member" /\ p # "jesus"
    /\ member' = [member EXCEPT ![p] = "removed"] /\ agent' = [agent EXCEPT ![p] = FALSE]
    /\ reads' = [reads EXCEPT ![p] = FALSE]
    /\ UNCHANGED <<membership, inflight, badDelivery, streaming, leak, stray, crossed>>

OpensStream(p) == /\ member[p] = "member" /\ p # "jesus" /\ p \notin streaming
    /\ (StreamCheck = "each" \/ Readable(p))
    /\ streaming' = streaming \cup {p}
    /\ UNCHANGED <<member, agent, membership, inflight, badDelivery, reads, leak, stray, crossed>>

StreamSendsRepoEvent(p) == /\ p \in streaming
    /\ (StreamCheck = "open" \/ Readable(p))
    /\ leak' = (leak \/ ~Readable(p))
    /\ UNCHANGED <<member, agent, membership, inflight, badDelivery, reads, streaming, stray, crossed>>

StreamEnds(p) == /\ p \in streaming /\ StreamCheck = "each" /\ member[p] # "member"
    /\ streaming' = streaming \ {p}
    /\ UNCHANGED <<member, agent, membership, inflight, badDelivery, reads, leak, stray, crossed>>

AgentCalls(p) == /\ agent[p]
    /\ (Gate = "routes" \/ Readable(p))
    /\ stray' = (stray \/ ~Readable(p))
    /\ UNCHANGED <<member, agent, membership, inflight, badDelivery, reads, streaming, leak, crossed>>

OwnRouteLoads(p, r) == /\ agent[p] /\ Readable(p)
    /\ (Lookup = "global" \/ r = "alpha")
    /\ crossed' = (crossed \/ r # "alpha")
    /\ UNCHANGED <<member, agent, membership, inflight, badDelivery, reads, streaming, leak, stray>>

Idle == /\ inflight = {} /\ UNCHANGED vars

Next == \/ \E p, q \in People : MemberInvites(p, q) \/ AgentSends(p, q)
        \/ \E p \in People : InviteeJoins(p) \/ MemberRegistersAgent(p) \/ MemberRemoved(p) \/ OutsiderSends(p)
                             \/ AccessChanges(p) \/ OpensStream(p) \/ StreamSendsRepoEvent(p) \/ StreamEnds(p)
                             \/ AgentCalls(p)
        \/ \E p \in People, r \in Repos : OwnRouteLoads(p, r)
        \/ \E m \in inflight : HubDelivers(m)
        \/ Idle

OnlyMembersReachAgents == ~badDelivery
OnlyReadersSeeRepositoryEvents == ~leak
OutsidersNeverJoin == member["eve"] = "outside"
AgentsOnlyUnderMembers == \A p \in People : agent[p] => member[p] = "member"
BoundAgentsReachNothingUnread == ~stray
OwnRoutesStayInTheirRepository == ~crossed
====
