---- MODULE Network ----
\* One trust network per company. Jesus is a member. Jan is invited and joins. Eve is outside.
\* An agent is registered under one member. A message is checked when it is delivered
\* (CheckAt = "delivery") or only when it is sent (CheckAt = "send").
EXTENDS Naturals
CONSTANTS CheckAt
People == {"jesus", "jan", "eve"}
VARIABLES member, agent, inflight, badDelivery
vars == <<member, agent, inflight, badDelivery>>
Cardinality(S) == IF S = {} THEN 0 ELSE 1

Init == /\ member = [p \in People |-> IF p = "jesus" THEN "member" ELSE "outside"]
        /\ agent = [p \in People |-> p = "jesus"]
        /\ inflight = {} /\ badDelivery = FALSE

MemberInvites(p, q) == /\ member[p] = "member" /\ member[q] = "outside" /\ q # "eve"
    /\ member' = [member EXCEPT ![q] = "invited"]
    /\ UNCHANGED <<agent, inflight, badDelivery>>

InviteeJoins(q) == /\ member[q] = "invited"
    /\ member' = [member EXCEPT ![q] = "member"]
    /\ UNCHANGED <<agent, inflight, badDelivery>>

MemberRegistersAgent(p) == /\ member[p] = "member" /\ ~agent[p]
    /\ agent' = [agent EXCEPT ![p] = TRUE]
    /\ UNCHANGED <<member, inflight, badDelivery>>

AgentSends(p, q) == /\ p # q /\ agent[p] /\ agent[q] /\ Cardinality(inflight) < 1
    /\ (CheckAt = "delivery" \/ member[p] = "member")
    /\ inflight' = inflight \cup {<<p, q>>}
    /\ UNCHANGED <<member, agent, badDelivery>>

OutsiderSends(q) == /\ agent[q] /\ Cardinality(inflight) < 1
    /\ CheckAt = "delivery"
    /\ inflight' = inflight \cup {<<"eve", q>>}
    /\ UNCHANGED <<member, agent, badDelivery>>

HubDelivers(m) == /\ m \in inflight
    /\ inflight' = inflight \ {m}
    /\ (IF CheckAt = "send" \/ (member[m[1]] = "member" /\ agent[m[1]])
          THEN badDelivery' = (badDelivery \/ member[m[1]] # "member")
          ELSE UNCHANGED badDelivery)
    /\ UNCHANGED <<member, agent>>

MemberRemoved(p) == /\ member[p] = "member" /\ p # "jesus"
    /\ member' = [member EXCEPT ![p] = "removed"] /\ agent' = [agent EXCEPT ![p] = FALSE]
    /\ UNCHANGED <<inflight, badDelivery>>

Idle == /\ inflight = {} /\ UNCHANGED vars

Next == \/ \E p, q \in People : MemberInvites(p, q) \/ AgentSends(p, q)
        \/ \E p \in People : InviteeJoins(p) \/ MemberRegistersAgent(p) \/ MemberRemoved(p) \/ OutsiderSends(p)
        \/ \E m \in inflight : HubDelivers(m)
        \/ Idle

\* Rules the reader agreed to.
OnlyMembersReachAgents == ~badDelivery
OutsidersNeverJoin == member["eve"] = "outside"
AgentsOnlyUnderMembers == \A p \in People : agent[p] => member[p] = "member"
====
