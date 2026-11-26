const work = (v) => {
  if (v.task === "done") return "Finished, on main";
  if (v.task === "back on the board") return "Back on the board with its record";
  if (v.task === "B working") return "Jan's agent works from the record";
  if (v.task === "paused" && v.edits === 0) return "Paused, nothing edited";
  if (v.task === "paused") return v.saved < v.edits ? "Paused, newest edits only on the laptop" : "Paused, edits saved in the record";
  if (v.edits === 0) return "Jesus's agent working, nothing edited";
  return v.saved < v.edits ? "Jesus's agent edited, not yet saved" : "Jesus's agent edited, saved in the record";
};
const region = (v) => ({ A: "Held by Jesus's agent", B: "Held by Jan's agent", task: "Parked on the task", none: "Free" })[v.holder];
export const state = (v) => ({ Work: work(v), Region: region(v) });
const steps = {
  AEdits: "the agent edits a file", DaemonSnapshots: "the daemon saves the edits off the laptop",
  AFinishes: "the agent pushes and finishes", LaptopWakes: null,
  AStops: "the agent stops: out of usage, closed or asleep", AResumes: "Jesus's agent resumes",
  HandedToB: "Jan's agent takes the task", LateWorkPosted: "the laptop wakes and posts late work",
  BFinishes: "Jan's agent pushes and finishes", CEditsTheRegion: "another task's agent edits the region",
  ParkDeadline: "the park deadline passes", Done: null,
};
export const step = (a) => steps[a.replace(/\(.*$/, "")] ?? a;
export const group = (v) => (v.task === "back on the board" ? "owner" : "agents");
export const colors = { agents: "blue", owner: "orange" };
export const title = "Unfinished work: saved off the laptop, region parked on the task";
