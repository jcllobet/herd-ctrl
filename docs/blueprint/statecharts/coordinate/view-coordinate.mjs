const labels = {
  "A holds the file": "A holds the file",
  "exchange notes": "Agents swap one note",
  "talk about the change": "Agents compare plans",
  "task owner decides": "Task owner decides",
  "debate": "Debate",
  "pareto": "Pareto judge",
  "owners asked": "Owners asked",
};
export const state = (v) => labels[v.phase] ?? `Settled: ${v.phase}`;
const steps = {
  BHookSeesIntent: (f, t) => t.overlap === "other region" ? "B's edit is in another part" : (t.overlap === "same region, compatible" ? "B's edit overlaps, plans fit" : "B's edit overlaps, plans clash"),
  NotesExchanged: () => "notes swapped", AgentsAgreeAShape: () => "they agree one shape",
  AgentsFindAConflict: () => "the plans cannot both land",
  OtherAgentAccepts: () => "the other agent accepts", OtherAgentContests: () => "the other agent objects",
  DebateRound: () => null, DebateAgrees: () => "they agree",
  DebateDeadlocks: (f, t) => t.phase === "pareto" ? "no agreement by the deadline [Pareto on]" : "no agreement by the deadline",
  JudgePicks: () => "the judge picks", OwnersDecide: () => "the owners decide",
  BEdits: () => null, Done: () => null,
};
export const step = (action, from, to) => (steps[action.replace(/\(.*$/, "")] ?? (() => action))(from, to);
export const group = (v) => v.humansAsked ? "human" : (["pareto", "pareto picked"].includes(v.phase) ? "option" : "agents");
export const colors = { agents: "blue", human: "orange", option: "purple" };
export const title = "Two agents, one file: silent coordination and the conflict ladder";
