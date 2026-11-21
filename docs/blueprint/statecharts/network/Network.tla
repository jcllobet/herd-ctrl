---- MODULE Network ----
EXTENDS Naturals
CONSTANTS CheckAt
People == {"jesus", "jan", "eve"}
VARIABLES member, agent, membership, inflight, badDelivery
vars == <<member, agent, membership, inflight, badDelivery>>
Cardinality(S) == IF S = {} THEN 0 ELSE 1

Init == /\ member = [p \in People |-> IF p = "jesus" THEN "member" ELSE "outside"]
        /\ agent = [p \in People |-> p = "jesus"]
        /\ membership = [p \in People |-> IF p = "jesus" THEN 1 ELSE 0]
        /\ inflight = {} /\ badDelivery = FALSE

MemberInvites(p, q) == /\ member[p] = "member" /\ member[q] \in {"outside", "removed"} /\ q # "eve"
    /\ membership[q] < 2
    /\ member' = [member EXCEPT ![q] = "invited"]
    /\ UNCHANGED <<agent, membership, inflight, badDelivery>>

InviteeJoins(q) == /\ member[q] = "invited"
    /\ member' = [member EXCEPT ![q] = "member"] /\ membership' = [membership EXCEPT ![q] = membership[q] + 1]
    /\ UNCHANGED <<agent, inflight, badDelivery>>

MemberRegistersAgent(p) == /\ member[p] = "member" /\ ~agent[p]
    /\ agent' = [agent EXCEPT ![p] = TRUE]
    /\ UNCHANGED <<member, membership, inflight, badDelivery>>

AgentSends(p, q) == /\ p # q /\ agent[p] /\ agent[q] /\ Cardinality(inflight) < 1
    /\ (CheckAt = "delivery" \/ member[p] = "member")
    /\ inflight' = inflight \cup {<<p, q, membership[p]>>}
    /\ UNCHANGED <<member, agent, membership, badDelivery>>

OutsiderSends(q) == /\ agent[q] /\ Cardinality(inflight) < 1
    /\ CheckAt = "delivery"
    /\ inflight' = inflight \cup {<<"eve", q, membership["eve"]>>}
    /\ UNCHANGED <<member, agent, membership, badDelivery>>

HubDelivers(m) == /\ m \in inflight
    /\ inflight' = inflight \ {m}
    /\ (IF CheckAt = "send" \/ (member[m[1]] = "member" /\ agent[m[1]] /\ m[3] = membership[m[1]])
          THEN badDelivery' = (badDelivery \/ member[m[1]] # "member" \/ m[3] # membership[m[1]])
          ELSE UNCHANGED badDelivery)
    /\ UNCHANGED <<member, agent, membership>>

MemberRemoved(p) == /\ member[p] = "member" /\ p # "jesus"
    /\ member' = [member EXCEPT ![p] = "removed"] /\ agent' = [agent EXCEPT ![p] = FALSE]
    /\ UNCHANGED <<membership, inflight, badDelivery>>

Idle == /\ inflight = {} /\ UNCHANGED vars

Next == \/ \E p, q \in People : MemberInvites(p, q) \/ AgentSends(p, q)
        \/ \E p \in People : InviteeJoins(p) \/ MemberRegistersAgent(p) \/ MemberRemoved(p) \/ OutsiderSends(p)
        \/ \E m \in inflight : HubDelivers(m)
        \/ Idle

OnlyMembersReachAgents == ~badDelivery
OutsidersNeverJoin == member["eve"] = "outside"
AgentsOnlyUnderMembers == \A p \in People : agent[p] => member[p] = "member"
====
