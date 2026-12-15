export const title="Logical member recovery and durable mail";
export const state=v=>v.route===1?"Rebound / "+v.mail:(!v.oldLive?"Lost / "+v.proof+" / "+v.mail:"Live / "+v.mail);
export const step=a=>a;
