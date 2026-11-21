const labels = { ready: "Ready to claim", working: "Claimed, controller working", blocked: "Waiting for a human", completed: "Completed" };
export const state = (v) => v.state === "working" && v.slice === 2 ? "Slice used up, must check in" : labels[v.state];
const steps = {
  AgentClaims: "an agent claims it", AgentWorks: null, LeaseLapses: "the lease lapses",
  ControllerChecksIn: (f, t) => t.state === "completed" ? "check-in: done" : "check-in: renew or split",
  ControllerFinishes: "the controller finishes", ControllerAsksAHuman: "the controller asks a human",
  HumanAnswers: "a human answers", Done: null,
};
export const step = (action, from, to) => {
  if (action.startsWith("AgentWorks")) {
    if (to.badWrite && !from.badWrite) return "an agent with an old claim writes";
    if (JSON.stringify(to.myToken) !== JSON.stringify(from.myToken)) return "an old claim's write is refused";
    return to.slice === 2 && from.slice !== 2 ? "works through the slice" : null;
  }
  const s = steps[action.replace(/\(.*$/, "")];
  return typeof s === "function" ? s(from, to) : s;
};
export const title = "Task lifecycle: the claiming agent is in control";
