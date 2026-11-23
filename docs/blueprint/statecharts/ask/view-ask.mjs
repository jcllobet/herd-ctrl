const labels = {
  posted: "Question posted", "at the daemon": "At Jesus's daemon", "fork answering": "A read-only fork answers",
  "session answering": "The working session answers", "answered in the thread": "Answered in the thread",
  expired: "Expired, the asker told", refused: "Refused, an owner cannot read the fork's repository",
};
export const state = (v) => labels[v.q];
const steps = {
  SessionMoves: null, SessionChangesFolder: () => "the working session moves to another folder", RegisteredFolderChanges: () => "the registered folder comes to hold another repository", DaemonFlips: null, AskerReadsTheAnswer: null, AskerIsRemoved: () => "the asker is removed with the answer unread",
  HubRefuses: () => "an owner cannot read the repository the fork reads", HubHandsItToTheDaemon: () => "the hub hands it over",
  DaemonStartsAnAnswer: (f, t) => t.q === "expired" ? "its registered folder no longer holds the repository" : "the daemon starts an answer", AnswerPosted: () => "the answer is posted",
  DeadlinePasses: (f) => f.q === "fork answering" ? "the fork fails or the deadline passes" : "the deadline passes", Done: null,
};
export const step = (a, f, t) => { const s = steps[a.replace(/\(.*$/, "")]; return typeof s === "function" ? s(f, t) : s; };
export const title = "Ask another person's agent without interrupting it";
