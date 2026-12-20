import assert from "node:assert/strict";
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once, EventEmitter } from "node:events";
import { test } from "node:test";
import { openClaude } from "../dist/native/claude.js";

const UUID = "daddefac-0000-4000-8000-000000000001";
const fixture = `
import { createInterface } from "node:readline";
const args = process.argv.slice(2);
const arg = (name) => args[args.indexOf(name) + 1];
if (args.includes("--tools")) {
  if (arg("--tools") !== "Read,Grep,Glob" || arg("--disallowedTools") !== "mcp__*" ||
      arg("--setting-sources") !== "" || !args.includes("--strict-mcp-config")) process.exit(1);
}
const session = args.includes("--resume") ? arg("--resume") : arg("--session-id");
const stream = createInterface({input: process.stdin});
let model = arg("--model"), initialized = false;
const auto = arg("--permission-mode") === "auto";
if (auto && (arg("--permission-prompts") !== "none" || args.includes("--permission-prompt-tool"))) process.exit(1);
const emit = (m) => console.log(JSON.stringify({session_id: session, ...m}));
for await (const line of stream) {
  const msg = JSON.parse(line);
  if (msg.type === "control_request") {
    if (msg.request.subtype === "set_model") model = msg.request.model;
    emit({type:"control_response",response:{subtype:"success",request_id:msg.request_id,
      response:{current_permission_mode:auto && !args.includes("unsupported") ? "auto" : "plan"}}});
  }
  if (msg.type === "user") {
    const text = msg.message.content[0].text;
    if (text === "disconnect") process.exit(0);
    if (!initialized) {
      initialized = true;
      emit({type:"system",subtype:"init",model,permissionMode:auto && text !== "fallback" ? "auto" : "plan",
        ...(text === "mismatch" ? {session_id:"foreign"} : {})});
    }
    emit({type:"user",uuid:msg.uuid});
    if (text === "approval") {
      emit({type:"control_request",request_id:"native-a",request:{subtype:"can_use_tool",tool_name:"Write",input:{file_path:"sample.txt"}}});
    } else if (text === "grouped") {
      emit({type:"control_request",request_id:"native-group",request:{subtype:"can_use_tool",tool_name:"AskUserQuestion",input:{questions:[
        {question:"Which service?",options:[{label:"Pricing"}]},
        {question:"Which probes?",multiSelect:true,options:[{label:"Latency"},{label:"Errors"}]}
      ]}}});
    } else {
      emit({type:"result",subtype:"success",result:[model,args.includes("--resume"),arg("--permission-mode"),text].join("|")});
    }
  }
  if (msg.type === "control_response") {
    if (msg.response.request_id === "native-group") {
      const answers=msg.response.response.updatedInput?.answers;
      if (answers?.["Which service?"]!=="Pricing" || answers?.["Which probes?"]!=="Latency, Errors") process.exit(1);
      emit({type:"result",subtype:"success",result:"grouped accepted"});
      continue;
    }
    if (msg.response.request_id !== "native-a") process.exit(1);
    emit({type:"result",subtype:"success",result:msg.response.response.behavior});
  }
}
`;

async function setup(t, options={}) {
  const cwd = await mkdtemp(join(tmpdir(),"hoopoe-claude-fake-"));
  t.after(() => rm(cwd,{recursive:true,force:true}));
  const script = join(cwd,"claude.mjs");
  await writeFile(script,fixture);
  const bus = new EventEmitter();
  const events = [];
  const {profileArgs=["--permission-mode","plan"],...launch}=options;
  const conn = await openClaude({executable:process.execPath,args:[script,...profileArgs],cwd,model:"initial",...launch}, (event) => {
    events.push(event);
    bus.emit(event.kind,event);
  });
  t.after(() => conn.close());
  return {conn,bus,events};
}

test("auto Development confirms native mode before input and refuses fallback or approval", {timeout:5000}, async t => {
  await assert.rejects(setup(t,{permissionMode:"auto"}),/native_claude_auto_profile_conflict/);
  await assert.rejects(setup(t,{permissionMode:"auto",profileArgs:["unsupported"]}),/native_claude_auto_unavailable/);
  for (const text of ["read","fallback","approval"]) {
    const {conn,bus,events} = await setup(t,{permissionMode:"auto",profileArgs:[]});
    const done = once(bus,"settled");
    await conn.submit({id:text,text});
    assert.equal((await done)[0].outcome,text==="read" ? "succeeded" : "unknown");
    assert.equal(events.some(event=>event.kind==="request"),false);
    assert.equal(events.some(event=>event.kind==="session" && event.permissionMode==="auto"),text!=="fallback");
    if (text==="fallback") assert.equal(events.some(event=>event.kind==="input"),false);
  }
});

test("read-only Review exposes a read-only toolset and refuses an approval request", {timeout:5000}, async t => {
  const {conn,bus,events} = await setup(t,{readOnly:true});
  let done = once(bus,"settled");
  await conn.submit({id:"read",text:"read"});
  assert.equal((await done)[0].outcome,"succeeded");
  done = once(bus,"settled");
  await conn.submit({id:"write",text:"approval"});
  assert.equal((await done)[0].outcome,"unknown");
  assert.equal(events.some(event => event.kind === "request"),false);
});

test("resumes the exact native session and switches model in the same process at the next turn", {timeout:5000}, async (t) => {
  const {conn,bus,events} = await setup(t,{nativeSessionId:UUID});
  let result = once(bus,"settled");
  await conn.submit({id:"one",text:"hello"});
  assert.equal((await result)[0].outcome,"succeeded");
  assert.deepEqual(events[0],{kind:"session",sessionId:UUID,model:"initial"});
  assert.equal(events[2].text,"initial|true|plan|hello");
  result = once(bus,"settled");
  await conn.submit({id:"two",text:"next",model:"next-model"});
  assert.equal((await result)[0].outcome,"succeeded");
  assert.deepEqual(events[4],{kind:"session",sessionId:UUID,model:"next-model"});
  assert.equal(events[6].text,"next-model|true|plan|next");
});

test("native approval is parked until answered exactly once", {timeout:5000}, async (t) => {
  const {conn,bus,events} = await setup(t);
  const request = once(bus,"request");
  await conn.submit({id:"one",text:"approval"});
  assert.deepEqual((await request)[0],{kind:"request",turnId:"one",requestId:"native-a",requestKind:"approval",detail:"Write"});
  assert.equal(events.some(event => event.kind === "settled"),false);
  await assert.rejects(conn.submit({id:"early",text:"no second turn"}),/unfinished/);
  await assert.rejects(conn.answer("wrong",{kind:"allow"}),/not pending/);
  const done = once(bus,"settled");
  await conn.answer("native-a",{kind:"deny"});
  await assert.rejects(conn.answer("native-a",{kind:"allow"}),/not pending/);
  assert.equal((await done)[0].outcome,"succeeded");
  assert.equal(events.at(-2).text,"deny");
});

test("disconnect and native session mismatch cannot create false receipts or retry the turn", {timeout:5000}, async (t) => {
  for (const text of ["disconnect","mismatch"]) {
    const {conn,bus,events} = await setup(t);
    const done = once(bus,"settled");
    await conn.submit({id:text,text});
    assert.equal((await done)[0].outcome,"unknown");
    assert.equal(events.some(event => event.kind === "input"),false);
    await assert.rejects(conn.submit({id:"replay",text}),/closed/);
  }
});

test("Claude grouped native Ask preserves each question and multi-selection", {timeout:5000}, async (t)=>{
  const {conn,bus}=await setup(t);
  const pending=once(bus,"request");
  await conn.submit({id:"ask",text:"grouped"});
  const [request]=await pending;
  assert.deepEqual(request.questions,[
    {prompt:"Which service?",options:["Pricing"]},
    {prompt:"Which probes?",multi:true,options:["Latency","Errors"]},
  ]);
  const finished=once(bus,"settled");
  await conn.answer(request.requestId,{kind:"input",answers:[["Pricing"],["Latency","Errors"]]});
  assert.equal((await finished)[0].outcome,"succeeded");
});
