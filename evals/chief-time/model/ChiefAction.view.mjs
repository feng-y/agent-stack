export const title="Chief action lifecycle (two independent Todos)";
export const state=v=>Object.values(v.action).sort().join(" / ");
export const step=a=>a;
