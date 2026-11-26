const w = { queued: "Wake queued on the server", "handed to the session": "Handed to the session", claimed: "Claimed by one turn", "expired, owner told": "Expired, owner told" };
export const state = (v) => ({ Wake: w[v.wake], Session: v.session === "closed" ? (v.harness === "t3" ? "T3 server stopped" : "Session closed") : v.session === "busy" ? "Turn running" : "Idle" });
const steps = {
  DaemonDelivers: "the daemon delivers", T3RefusesWhileStopped: "T3 refuses, daemon starts T3 and retries",
  TurnEnds: "the turn ends", TurnClaims: "the turn claims the wake", WatcherRedelivers: "the watcher redelivers",
  DaemonFlips: null, WakeExpires: "the deadline passes", Done: null,
};
export const step = (a) => steps[a.replace(/\(.*$/, "")] ?? a;
export const title = "Idle wake: daemon on the laptop, watcher on the server";
