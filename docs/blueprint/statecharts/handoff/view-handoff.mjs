const who = { A: "Jesus's agent", B: "Jan's agent" };
const owner = { A: "Jesus", B: "Jan" };
export const state = (v) => {
  let s;
  if (v.task === "working") s = v.usage[v.ctl] ? `${who[v.ctl]} working` : `${who[v.ctl]} holds it with no usage left`;
  else if (v.task === "paused") s = v.vetoed ? `Paused, ${owner[v.pausedBy]} vetoed the handoff` : `Paused, ${who[v.pausedBy]} out of usage`;
  else if (v.task === "offered") s = `Offered to ${who[v.offers.find((a) => a !== v.pausedBy) ?? v.offers[0]]}, ${owner[v.pausedBy]} may veto`;
  else if (v.task === "done") s = "Finished";
  else s = "Back on the board, owner told";
  if (v.takers.length > 1) s += ", two agents took it";
  if (v.overSuccessor) s += ", the former controller wrote over it";
  else if (v.staleWrite) s += ", a former controller wrote";
  if (v.takenAfterVeto) s += ", taken after a veto";
  return s;
};
const steps = {
  ControllerRunsOut: "the controller runs out of usage", UsageResets: "its usage limit resets", OtherWorkUsesItUp: "other work uses up its usage",
  AgentWrites: (f, t) => {
    if (t.overSuccessor && !f.overSuccessor) return "the former controller comes back and writes over the new one";
    if (t.staleWrite && !f.staleWrite) return "the former controller comes back and writes";
    if (t.myEpoch.A < f.myEpoch.A || t.myEpoch.B < f.myEpoch.B) return "the former controller's write is refused";
    return null;
  },
  WatcherOffers: "the watcher offers it", OwnerVetoes: "the paused agent's owner vetoes", OfferExpires: "nobody takes it in time",
  PausedAgentResumes: "the paused agent resumes, usage back", SuccessorClaims: "the offered agent claims it",
  ControllerFinishes: "the controller finishes", ParkDeadline: "the park deadline passes", Done: null,
};
export const step = (a, f, t) => {
  const s = steps[a.replace(/\(.*$/, "")];
  return typeof s === "function" ? s(f, t) : s;
};
export const group = (v) => (v.task === "back on the board" || v.vetoed ? "owner" : "agents");
export const colors = { agents: "blue", owner: "orange" };
export const title = "Handoff: the watcher moves a paused task to an agent with usage left";
