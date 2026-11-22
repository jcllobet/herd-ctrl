const labels = {
  ready: "Ready to claim", working: "Claimed, controller working", blocked: "Waiting for a human", completed: "Completed",
  paused: "Paused, work record posted", offered: "Offered to another agent, owner may veto",
  taken: "Held on Board by a client outside Pastor", failed: "Failed on Board", canceled: "Canceled on Board",
};
export const state = (v) => {
  if (v.state === "working" && v.slice === 2) return "Slice used up, must check in";
  if (v.state === "paused" && v.vetoed) return "Paused, owner vetoed the handoff";
  return labels[v.state];
};
const steps = {
  AgentClaims: "an agent claims it",
  ControllerStops: "the controller stops: out of usage, closed, asleep or lease lapsed",
  ControllerChecksIn: (f, t) => t.state === "completed" ? "check-in: done" : "check-in: renew or split",
  ControllerFinishes: "the controller finishes", ControllerAsksAHuman: "the controller asks a human",
  HumanAnswers: "a human answers", PausedAgentResumes: "the same agent resumes",
  WatcherOffers: "the watcher offers it to an agent with usage left", OwnerVetoes: "the owner vetoes",
  OfferExpires: "nobody takes it in time", SuccessorClaims: "the other agent claims it with the record",
  ParkDeadline: "the park deadline passes, owner told",
  BoardMoves: (f, t) => `on Board: ${f.board} to ${t.board}`,
  HubFollowsBoard: (f, t) => `the hub follows Board: ${t.state}, the controller told`, Done: null,
};
export const step = (action, from, to) => {
  if (action.startsWith("AgentWorks")) {
    if (to.badWrite && !from.badWrite) return "an agent with an old claim writes";
    if (to.staleWrite && !from.staleWrite) return "a write lands after Board ended the claim";
    if (JSON.stringify(to.myToken) !== JSON.stringify(from.myToken)) return "an old claim's write is refused";
    return to.slice === 2 && from.slice !== 2 ? "works through the slice" : null;
  }
  const s = steps[action.replace(/\(.*$/, "")];
  return typeof s === "function" ? s(from, to) : s;
};
export const group = (v) => (["blocked"].includes(v.state) || v.vetoed ? "human" : "agents");
export const colors = { agents: "blue", human: "orange" };
export const title = "Task lifecycle: the claiming agent is in control, and unfinished work pauses";
