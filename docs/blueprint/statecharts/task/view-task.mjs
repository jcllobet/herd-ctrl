const labels = {
  ready: "Ready to claim", working: "Claimed, controller working", blocked: "Waiting for a human", completed: "Completed",
  paused: "Paused, work record posted", offered: "Offered to another agent, owner may veto",
  taken: "Held on Board by a client outside Pastor", failed: "Failed on Board", canceled: "Canceled on Board",
  suggested: "Suggested by a member who cannot read the repository", declined: "Declined by a developer of the repository",
};
export const state = (v) => {
  let s;
  if (v.state === "working" && v.slice === 2) s = "Slice used up, must check in";
  else if (v.state === "paused" && v.vetoed) s = "Paused, owner vetoed the handoff";
  else s = labels[v.state];
  if (v.earlyHeard) s += ", an agent heard of it before a developer accepted it";
  if (v.movedByOutsider) s += ", moved by someone who cannot read the repository";
  return s;
};
const steps = {
  AgentClaims: (f, t) => (t.earlyHeard && !f.earlyHeard ? "an agent claims a suggestion nobody accepted" : "an agent claims it"),
  HubTellsAgents: (f, t) => (t.earlyHeard && !f.earlyHeard ? "the hub tells the agents about a suggestion nobody accepted" : null),
  ControllerStops: "the controller stops: out of usage, closed, asleep or lease lapsed",
  ControllerChecksIn: (f, t) => t.state === "completed" ? "check-in: done" : "check-in: renew or split",
  ControllerFinishes: "the controller finishes", ControllerAsksAHuman: "the controller asks a human",
  HumanAnswers: "a human answers", PausedAgentResumes: "the same agent resumes",
  WatcherOffers: "the watcher offers it to an agent with usage left", OwnerVetoes: "the owner vetoes",
  OfferExpires: "nobody takes it in time", SuccessorClaims: "the other agent claims it with the record",
  ParkDeadline: "the park deadline passes, owner told",
  ReaderAccepts: "a developer of the repository accepts it", ReaderDeclines: "a developer of the repository declines it",
  BoardMoves: (f, t) => `on Board, ${t.lastBy === "member" ? "someone who cannot read the repository" : "a developer"}: ${f.board} to ${t.board}`,
  HubClaimLapses: "the hub's Board claim lapses", HubRetakesItsClaim: "the hub takes its Board claim again",
  HubFollowsBoard: (f, t) => {
    if (t.movedByOutsider && !f.movedByOutsider) return `the hub follows a change by someone who cannot read the repository: ${t.state}`;
    if (t.state === "suggested") return "the submitter reopens it: suggested again";
    if (f.state === "suggested" && t.state === "canceled" && f.lastBy === "member") return "the submitter withdraws it";
    return `the hub follows Board: ${t.state}, the controller told`;
  },
  HubPutsBoardBack: "the hub does not follow it and puts the task on a new card, readers told",
  Done: null,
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
export const group = (v) => (["blocked", "suggested", "declined"].includes(v.state) || v.vetoed ? "human" : "agents");
export const colors = { agents: "blue", human: "orange" };
export const title = "Task lifecycle: suggestions wait for a developer, the claiming agent is in control, and unfinished work pauses";
