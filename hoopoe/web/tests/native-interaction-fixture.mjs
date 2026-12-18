import assert from 'node:assert/strict';
import {appendFileSync} from 'node:fs';
import {NativeRuntimeHost} from '../../core/dist/native/host.js';
import {serveNativeSocket} from '../../core/dist/native/stdio.js';

const root=process.argv[2];
const opener=async (_options,emit)=>{
  let active, request;
  const settle=outcome=>{emit({kind:'settled',turnId:active.id,outcome});active=undefined;};
  return {
    async submit(turn){
      active=turn;
      emit({kind:'input',turnId:turn.id,nativeTurnId:'fixture-'+turn.id});
      if(turn.text==='Stop me')return;
      if(turn.text.startsWith('Queue ')){
        appendFileSync(root+'/wire.jsonl',JSON.stringify({kind:'queued',text:turn.text})+'\n');
        emit({kind:'text',turnId:turn.id,text:'Edited follow-up ran'});
        settle('succeeded');
        return;
      }
      request='approval';
      emit({kind:'request',turnId:turn.id,requestId:request,requestKind:'approval',detail:'Create the fixture receipt'});
    },
    async answer(id,answer){
      assert.equal(id,request);
      appendFileSync(root+'/wire.jsonl',JSON.stringify({kind:answer.kind,answers:answer.answers})+'\n');
      if(answer.kind==='allow'){
        request='grouped';
        emit({kind:'request',turnId:active.id,requestId:request,requestKind:'input',
          questions:[{prompt:'Which service?',options:['Search','Pricing']},{prompt:'Which probes?',options:['Latency','Errors'],multi:true}]});
      }else{
        emit({kind:'text',turnId:active.id,text:answer.kind==='deny'?'Declined once':'Grouped input received'});
        settle('succeeded');
      }
    },
    async interrupt(){
      appendFileSync(root+'/wire.jsonl',JSON.stringify({kind:'interrupt'})+'\n');
      settle('interrupted');
    },
    async close(){},
  };
};
const programs={claude:{executable:'fixture'},codex:{executable:'fixture'}};
const host=new NativeRuntimeHost(root+'/native.db',programs,{claude:opener,codex:opener},true);
await serveNativeSocket(host,root+'/runtime.sock');
console.log('ready');
