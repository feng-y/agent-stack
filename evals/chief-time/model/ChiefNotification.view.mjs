export const title="Chief notification fencing and durable settlement";
export const state=v=>v.phase==="settled"?"Settled: "+v.disposition:v.phase+" / wake "+v.epoch;
export const step=a=>a;
