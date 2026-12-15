export const title = "Chief readiness gate: dependency, decision and action";
export const state = v => !v.upstream ? "Waiting for dependency" : v.decision === "pending" ? "Waiting for user" : v.manual ? "Manual" : v.completed ? "Completed" : "Eligible";
export const step = a => a;
