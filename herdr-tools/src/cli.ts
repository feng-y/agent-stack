#!/usr/bin/env node
import { setTimeout as sleep } from 'node:timers/promises';
import { parseArgs } from 'node:util';
import { HerdrClient } from './client.js';
import { pushAgentStatus } from './status-push.js';
import { HerdrError, PROTOCOL } from './types.js';
import type { Answer } from './interaction.js';
import type { HistoryCursor, HistoryOptions } from './history.js';
import type { PictureQuery } from './picture.js';
import type { ResourceQuery } from './open-check.js';

const usage = 'herdr-tools version | attach <terminal> --binding HASH --message TEXT --file ABS_PATH [--file ABS_PATH] | open-check <terminal> --ref JSON | picture <terminal> --ref JSON | status <terminal> | status-event <terminal> | push-status <terminal> --sink ABS_PATH [--sink-arg=ARG] | watch-status <terminal> --sink ABS_PATH [--sink-arg=ARG] [--interval-ms=MS] [--count=N] | commands <terminal> | doctor | list [--local] | inspect <terminal> [--limit N] [--cursor JSON] | send <terminal> --binding HASH --message TEXT [--queue] [--recoverable] [--request-id ID] | history <terminal> [--direction older|newer] [--cursor JSON] [--limit N] | search <terminal> --query TEXT | glance <terminal> | resources <terminal> | queue <terminal> | pull-queue <terminal> --binding HASH --request HASH | queue-receipt <terminal> --binding HASH --request HASH | send-wait <terminal> --binding HASH --request ID | send-receipt <terminal> --binding HASH --request ID | interaction-receipt <terminal> --binding HASH --request HASH | card <terminal> | approve <terminal> --binding HASH --request HASH --decision allow_once|deny | answer <terminal> --binding HASH --request HASH --answers JSON';
function invalid(message: string): never { throw new HerdrError('invalid', message); }
async function dispatch(argv: string[]) {
  const command = argv[0];
  const client = new HerdrClient();
  if(command==='attach'){
    const {values,positionals}=parseArgs({args:argv.slice(1),options:{binding:{type:'string'},message:{type:'string'},file:{type:'string',multiple:true}},allowPositionals:true,strict:true});
    if(positionals.length!==1||!values.binding||values.message===undefined||!values.file?.length)invalid(usage);
    return client.attach(positionals[0]!,values.binding!,values.message!,values.file!);
  }
  if(command==='open-check'){
    const {values,positionals}=parseArgs({args:argv.slice(1),options:{ref:{type:'string'}},allowPositionals:true,strict:true});
    if(positionals.length!==1||!values.ref||Buffer.byteLength(values.ref)>4096)invalid(usage);
    let ref:ResourceQuery;
    try{ref=JSON.parse(values.ref!) as ResourceQuery;}catch{invalid('resource ref must be JSON');}
    return client.openCheck(positionals[0]!,ref!);
  }
  if(command==='picture'){
    const {values,positionals}=parseArgs({args:argv.slice(1),options:{ref:{type:'string'}},allowPositionals:true,strict:true});
    if(positionals.length!==1||!values.ref||Buffer.byteLength(values.ref)>4096)invalid(usage);
    let ref:PictureQuery;
    try{ref=JSON.parse(values.ref!) as PictureQuery;}catch{invalid('picture ref must be JSON');}
    return client.picture(positionals[0]!,ref!);
  }
  if(command==='version'&&argv.length===1)return client.version();
  if(command==='status'&&argv.length===2)return client.status(argv[1]!);
  if(command==='status-event'&&argv.length===2)return client.statusEvent(argv[1]!);
  if(command==='push-status'||command==='watch-status'){
    const {values,positionals}=parseArgs({args:argv.slice(1),options:{sink:{type:'string'},'sink-arg':{type:'string',multiple:true},
      ...(command==='watch-status'?{'interval-ms':{type:'string'},count:{type:'string'}}:{})},allowPositionals:true,strict:true});
    const sink=values.sink as string|undefined, args=(values['sink-arg']??[]) as string[];
    if(positionals.length!==1||!sink)invalid(usage);
    const worker=positionals[0]!, push=()=>pushAgentStatus(worker,sink,args,()=>client.statusEvent(worker));
    if(command==='push-status')return push();
    const interval=values['interval-ms']===undefined?2000:Number(values['interval-ms']);
    const count=values.count===undefined?Infinity:Number(values.count);
    if(!Number.isSafeInteger(interval)||interval<500||interval>300000||
       (count!==Infinity&&(!Number.isSafeInteger(count)||count<1||count>100000)))invalid('invalid status watch interval or count');
    let attempts=0,confirmed=0,pending=0;
    for(;attempts<count;attempts++){
      try{
        const result=await push();
        if(result.drained.length){confirmed+=result.drained.length;console.log(JSON.stringify({protocol:PROTOCOL,ok:true,result}));}
      }catch(e){
        if(e instanceof HerdrError&&e.code==='invalid')throw e;
        pending++;
        console.log(JSON.stringify({protocol:PROTOCOL,ok:false,error:{code:e instanceof HerdrError?e.code:'unavailable',message:'status confirmation pending'}}));
      }
      if(attempts+1<count)await sleep(interval);
    }
    return {attempts,confirmed,pending};
  }
  if(command==='commands'&&argv.length===2)return client.commands(argv[1]!);
  if (command === 'doctor' && argv.length === 1) return client.doctor();
  if (command === 'list') {
    const {values, positionals} = parseArgs({args: argv.slice(1), options: {local: {type: 'boolean'}}, allowPositionals: true, strict: true});
    if (positionals.length) invalid(usage);
    return client.listAgents({local: values.local});
  }
  if (command === 'inspect') {
    const {values, positionals} = parseArgs({args: argv.slice(1), options: {limit: {type: 'string'}, cursor: {type: 'string'}}, allowPositionals: true, strict: true});
    if (positionals.length !== 1) invalid(usage);
    let cursor: unknown;
    if (values.cursor !== undefined) {
      if (Buffer.byteLength(values.cursor) > 4096) invalid('cursor too large');
      try { cursor = JSON.parse(values.cursor); } catch { invalid('cursor must be JSON'); }
    }
    return client.inspect(positionals[0]!, {limit: values.limit === undefined ? 80 : Number(values.limit), cursor});
  }
  if(command==='glance'&&argv.length===2)return client.glance(argv[1]!);
  if(command==='history'||command==='search'||command==='resources'){
    const {values,positionals}=parseArgs({args:argv.slice(1),options:{
      direction:{type:'string'},cursor:{type:'string'},limit:{type:'string'},query:{type:'string'}
    },allowPositionals:true,strict:true});
    if(positionals.length!==1)invalid(usage);
    if(values.direction!==undefined&&values.direction!=='older'&&values.direction!=='newer')invalid('invalid history direction');
    let cursor:HistoryCursor|undefined;
    if(values.cursor!==undefined){
      if(Buffer.byteLength(values.cursor)>4096)invalid('cursor too large');
      try{cursor=JSON.parse(values.cursor) as HistoryCursor;}catch{invalid('cursor must be JSON');}
    }
    const options:HistoryOptions={direction:values.direction as HistoryOptions['direction'],cursor,
      limit:values.limit===undefined?undefined:Number(values.limit)};
    if(command==='search'){
      if(values.query===undefined)invalid('search query required');
      return client.search(positionals[0]!,values.query!,options);
    }
    if(values.query!==undefined)invalid('unexpected query');
    return command==='history'?client.history(positionals[0]!,options):client.resources(positionals[0]!,options);
  }
  if(command==='queue'&&argv.length===2)return client.queue(argv[1]!);
  if(command==='pull-queue'||command==='queue-receipt'||command==='interaction-receipt'||command==='send-receipt'||command==='send-wait'){
    const {values,positionals}=parseArgs({args:argv.slice(1),options:{binding:{type:'string'},request:{type:'string'}},allowPositionals:true,strict:true});
    if(positionals.length!==1||!values.binding||!values.request)invalid(usage);
    if(command==='send-wait')
      return {receipt:await client.sendWait(positionals[0]!,values.binding!,values.request!)};
    if(command==='send-receipt')
      return {receipt:await client.sendReceipt(positionals[0]!,values.binding!,values.request!)};
    if(command==='interaction-receipt')
      return {receipt:await client.interactionReceipt(positionals[0]!,values.binding!,values.request!)};
    return command==='pull-queue'?client.pullQueue(positionals[0]!,values.binding!,values.request!):
      {receipt:await client.queueReceipt(positionals[0]!,values.binding!,values.request!)};
  }
  if(command==='card' && argv.length===2) return client.card(argv[1]!);
  if(command==='approve' || command==='answer'){
    const {values,positionals}=parseArgs({args:argv.slice(1),options:{
      binding:{type:'string'},request:{type:'string'},decision:{type:'string'},answers:{type:'string'}
    },allowPositionals:true,strict:true});
    if(positionals.length!==1 || !values.binding || !values.request)invalid(usage);
    const addr=positionals[0]!;
    if(command==='approve'){
      if(values.answers!==undefined || (values.decision!=='allow_once' && values.decision!=='deny'))invalid(usage);
      return client.approve(addr,values.binding!,values.request!,values.decision!);
    }
    if(values.decision!==undefined || !values.answers || Buffer.byteLength(values.answers)>24000)invalid(usage);
    let answers:Answer[];
    try{answers=JSON.parse(values.answers!) as Answer[];}catch{invalid('answers must be JSON');}
    return client.answer(addr,values.binding!,values.request!,answers!);
  }
  if (command === 'send') {
    const {values, positionals} = parseArgs({args: argv.slice(1), options: {binding: {type: 'string'}, message: {type: 'string'}, queue: {type: 'boolean'}, recoverable: {type: 'boolean'}, 'request-id': {type: 'string'}}, allowPositionals: true, strict: true});
    if (positionals.length !== 1 || !values.binding || !values.message) invalid(usage);
    return client.send(positionals[0]!, values.binding!, values.message!, {queue: values.queue,recoverable:values.recoverable,requestId:values['request-id']});
  }
  return invalid(usage);
}
export async function main(argv = process.argv.slice(2)): Promise<number> {
  if (argv.length === 1 && ['--help', '-h'].includes(argv[0]!)) {
    console.log(usage);
    return 0;
  }
  try {
    console.log(JSON.stringify({protocol: PROTOCOL, ok: true, result: await dispatch(argv)}));
    return 0;
  } catch (e) {
    const err = e instanceof HerdrError ? e :
      new HerdrError(e instanceof TypeError && String((e as NodeJS.ErrnoException).code ?? '').startsWith('ERR_PARSE_ARGS') ? 'invalid' : 'unavailable',
        e instanceof Error ? e.name : 'operation unavailable');
    console.log(JSON.stringify({protocol: PROTOCOL, ok: false, error: {code: err.code, message: err.message}}));
    return 1;
  }
}
process.exitCode = await main();
