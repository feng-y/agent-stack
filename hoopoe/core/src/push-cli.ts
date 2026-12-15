#!/usr/bin/env node
// Thin compatibility entry for the current loopback Python host. The target
// TS host imports HoopoePush directly; no second push implementation.
import {HoopoePush} from './push.js';
import type {PushSnapshot} from './push.js';
import {isAbsolute} from 'node:path';
async function run(){
  const [operation,dir]=process.argv.slice(2);
  if(!dir||!isAbsolute(dir)||!['status','subscribe','unsubscribe','sync','test'].includes(operation??''))
    throw Error('invalid push command');
  let input='';
  for await(const chunk of process.stdin){
    input+=String(chunk);
    if(Buffer.byteLength(input)>4*1024*1024)throw Error('push request too large');
  }
  const data=JSON.parse(input||'{}'),push=new HoopoePush(dir);
  if(operation==='status')return push.status();
  if(operation==='subscribe')return push.subscribe(data.subscription,data.snapshot as PushSnapshot);
  if(operation==='unsubscribe')return push.unsubscribe(data.endpoint);
  if(operation==='test')return push.test(data.endpoint);
  return push.sync(data.snapshot as PushSnapshot);
}
try{console.log(JSON.stringify({ok:true,result:await run()}));}
catch{console.log(JSON.stringify({ok:false,error:'push operation unavailable or invalid'}));process.exitCode=1;}
