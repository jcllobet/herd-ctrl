const who = (v, p) => ({ outside: "outside", invited: "invited", member: v.agent[p] ? "member with an agent" : "member", removed: "removed" }[v.member[p]]);
export const state = (v) => ({ Jan: who(v, "jan"), Message: v.inflight.length ? `from ${v.inflight[0][1]} in flight` : (v.badDelivery ? "a non-member's message was delivered" : "none in flight") });
const steps = { MemberInvites: "Jesus invites Jan", InviteeJoins: "Jan joins", MemberRegistersAgent: "registers an agent", AgentSends: "an agent sends", OutsiderSends: "Eve's agent sends", HubDelivers: "the hub delivers or drops it", MemberRemoved: "Jan is removed", Idle: null, Next: "the hub delivers it" };
export const step = (a) => steps[a.replace(/\(.*$/, "")] ?? a;
export const title = "Joining the trust network";
