"""Drive the shipped herdr/main.js under node with stub gpui/herdr modules."""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
import unittest

HERDR=Path(__file__).resolve().parents[1]/"src"/"chief_time"/"herdr"
NODE=shutil.which("node")

STUBS={
"gpui-kit":"""
const el=new Proxy(function(){},{get:(_t,k)=>k==="then"?undefined:()=>el,apply:()=>el});
export class View{}
export const div=()=>el;
""",
"gpui-base":"""
const el=new Proxy(function(){},{get:(_t,k)=>k==="then"?undefined:()=>el,apply:()=>el});
export const v_flex=()=>el,h_flex=()=>el,Input={new:()=>el},TextView={markdown:()=>el};
export const ScrollHandle={new:()=>({offset:()=>({y:0}),viewport_size:()=>({height:0}),content_size:()=>({height:0}),scroll_to_item(){}})};
export const InputState={new:(o)=>{let v=o.value??"";const h={};return{value:()=>v,set_value:(x)=>{v=x;},
  on:(e,f)=>{h[e]=f;},focus(){},type:(x,cx)=>{v=x;h.change?.(null,cx);}};}};
""",
"herdr":"""
export const calls=[];export const fail={say:false};
const roster={profile:{},todos:[],memory:[],messages:[],members:[{member_id:"w1",handle:"worker",address:"t2",role:"worker"}]};
export async function exec(_cli,args){calls.push(args);
  if(args.includes("say")&&fail.say)return{code:1,stdout:"",stderr:"timeout"};
  return{code:0,stdout:JSON.stringify(args.includes("ui-state")?roster:{ok:true}),stderr:""};}
export const props=()=>({cli:"chief-time",root:"/profile",machine:"mac"});
export const theme=()=>({}),run=()=>{},checking=()=>false;
""",
}

DRIVER="""
import ChiefTime from "./main.js";
import {calls,fail} from "herdr";
const store=new Map();
globalThis.localStorage={getItem:k=>store.has(k)?store.get(k):null,setItem:(k,v)=>store.set(k,String(v)),removeItem:k=>store.delete(k)};
const pending=[];
const cx={notify(){},timer:{every(){}},spawn(f){const p=f(cx);pending.push(p);return p;}};
const settle=async()=>{while(pending.length)await pending.shift();};
const open=async()=>{const v=new ChiefTime();v.init({},cx);await settle();return v;};
const says=()=>calls.filter(a=>a.includes("say")).map(a=>a.slice(a.indexOf("say")));
const send=async(v)=>{v.send(cx);await settle();};
const out={};

// Draft addressed to a Worker, view closed and reopened, then sent.
let v=await open();v.choose("@worker",cx);v.input.type("fix composer",cx);
v=await open();out.reopen={recipient:v.recipient,body:v.input.value()};
calls.length=0;await send(v);out.reopen.say=says();

// Recipient picked after the body was typed, then reopened.
store.clear();v=await open();v.input.type("check retry",cx);v.choose("@worker",cx);
v=await open();out.choose_after_body={recipient:v.recipient};

// Send to a Worker fails, view reopened, user retries.
store.clear();v=await open();v.choose("@worker",cx);v.input.type("retry me",cx);
calls.length=0;fail.say=true;await send(v);await send(v);
fail.say=false;v=await open();out.retry={recipient:v.recipient};await send(v);
out.retry.say=says();out.retry.draft=store.get("chief-time:mac:/profile:draft")??null;
// Retry draft written by the previous build (no recipient field), then reopened.
store.clear();store.set("chief-time:mac:/profile:draft",JSON.stringify({body:"legacy",id:"a".repeat(32),sentBody:"legacy",sentRecipient:"@worker"}));
calls.length=0;v=await open();await send(v);out.legacy={say:says()};
// Send to a Worker fails, user toggles recipient away and back, then retries.
store.clear();v=await open();v.choose("@worker",cx);v.input.type("toggle",cx);
calls.length=0;fail.say=true;await send(v);fail.say=false;
v.choose("@chief",cx);v.choose("@worker",cx);await send(v);out.toggle={say:says()};
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE,"node is required to run the Herdr mod")
class HerdrComposerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/"package.json").write_text('{"type":"module"}')
            for f in ("main.js","config.js"):shutil.copy(HERDR/f,root/f)
            for name,src in STUBS.items():
                pkg=root/"node_modules"/name;pkg.mkdir(parents=True)
                (pkg/"package.json").write_text('{"type":"module","main":"index.js"}')
                (pkg/"index.js").write_text(src)
            (root/"driver.js").write_text(DRIVER)
            r=subprocess.run([NODE,"driver.js"],cwd=root,capture_output=True,text=True,timeout=60)
        if r.returncode:raise AssertionError(r.stderr)
        cls.out=json.loads(r.stdout)

    def test_reopened_draft_keeps_worker_recipient(self):
        o=self.out["reopen"]
        self.assertEqual((o["recipient"],o["body"]),("@worker","fix composer"))
        self.assertEqual([s[:3] for s in o["say"]],[["say","@worker","fix composer"]])

    def test_recipient_chosen_after_body_is_persisted(self):
        self.assertEqual(self.out["choose_after_body"]["recipient"],"@worker")

    def test_retry_after_reopen_reuses_recipient_and_message_id(self):
        o=self.out["retry"]
        self.assertEqual(o["recipient"],"@worker")
        self.assertEqual([s[1] for s in o["say"]],["@worker"]*3)
        self.assertEqual(len({s[-1] for s in o["say"]}),1,o["say"])
        self.assertIsNone(o["draft"])

    def test_retry_of_draft_saved_without_recipient_keeps_its_target(self):
        self.assertEqual(self.out["legacy"]["say"],[["say","@worker","legacy","--message-id","a"*32]])

    def test_retry_after_recipient_toggle_reuses_message_id(self):
        say=self.out["toggle"]["say"]
        self.assertEqual([s[1] for s in say],["@worker"]*2)
        self.assertEqual(say[0][-1],say[1][-1],say)


if __name__=="__main__":
    unittest.main()
