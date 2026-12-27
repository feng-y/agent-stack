export const title = "Chief notification fencing and durable settlement";
const labels = {
  idle: "Feedback queued",
  sending: "Sending wake",
  awaiting: "Waiting for claim",
  uncertain: "No durable claim",
  blocked: "Needs attention, feedback retained",
  superagentQueued: "SuperAgent waits for the same feedback",
  superagentRunning: "SuperAgent Run claimed feedback",
  running: "Chief claimed feedback",
};

export const state = ({ phase, disposition, epoch }) =>
  phase === "settled" ? `Settled: ${disposition}` : `${labels[phase]} / wake ${epoch}`;

const steps = {
  Take: "attach feedback to wake",
  Receipt: "transport confirms delivery",
  Lost: "no durable claim observed",
  Supersede: "fence the wake and keep the feedback",
  Claim: "current Chief claims the wake",
  SwitchChief: "fence old wake and move the same feedback",
  AdmitRun: "SuperAgent admits a Run",
  Settle: "persist the disposition",
};
export const step = (action) => steps[action] ?? action;
