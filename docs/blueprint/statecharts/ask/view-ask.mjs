const labels = {
  posted: "Question posted", "at the daemon": "At Jesus's daemon", "fork answering": "A read-only fork answers",
  "session answering": "The working session answers", "answered in the thread": "Answered in the thread",
  expired: "Expired, both owners told", "refused: asker cannot read the repo": "Refused, no repo access",
};
export const state = (v) => labels[v.q];
const steps = {
  SessionMoves: null, DaemonFlips: null, HubHandsItToTheDaemon: (f, t) => t.q.startsWith("refused") ? "the asker cannot read that repo" : "the hub hands it over",
  DaemonStartsAnAnswer: () => "the daemon starts an answer", AnswerPosted: () => "the answer is posted",
  DeadlinePasses: () => "the deadline passes", Done: null,
};
export const step = (a, f, t) => { const s = steps[a.replace(/\(.*$/, "")]; return typeof s === "function" ? s(f, t) : s; };
export const title = "Ask another person's agent without interrupting it";
