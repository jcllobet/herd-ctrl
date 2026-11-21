const label = {
  idle: "Planning", waiting: "Waiting for the region", holding: "Holds the region",
  edited: "Edited", committed: "Committed, not on main", pushed: "On main",
};
export const state = (v) => ({ "Agent A": label[v.pc.A], "Agent B": label[v.pc.B] });
const steps = {
  AgentPlansAnEdit: "plans an edit", WaitingAgentGetsTheRegion: "the region frees up",
  AgentEdits: "edits", AgentCommits: "commits", AgentPushes: "pushes to main",
  AgentRebases: "pulls and rebases", Finished: null,
};
export const step = (action) => steps[action.replace(/\(.*$/, "")] ?? action;
export const title = "Everyone on main, no worktrees";
