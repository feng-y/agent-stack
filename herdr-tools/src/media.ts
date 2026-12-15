import { createHash } from 'node:crypto';
import { arr,obj,str,isTreeRuntime } from './types.js';
import type { MediaRef, Runtime } from './types.js';
export const MAX_IMAGE_BYTES=2*1024*1024;
interface ImageRecord{ref:MediaRef;data:string;call_id:string|null}
function mimeOf(data:Buffer):MediaRef['mime']|null{
  if(data.length>=24&&data.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10]))&&data.subarray(12,16).toString()==='IHDR')return 'image/png';
  if(data.length>=4&&data[0]===255&&data[1]===216&&data[2]===255)return 'image/jpeg';
  if(data.length>=10&&['GIF87a','GIF89a'].includes(data.subarray(0,6).toString()))return 'image/gif';
  if(data.length>=16&&data.subarray(0,4).toString()==='RIFF'&&data.subarray(8,12).toString()==='WEBP')return 'image/webp';
  return null;
}
export function imagesInRecord(format:Runtime,value:unknown):ImageRecord[]{
  const r=obj(value),m=obj(r.message),p=obj(r.payload),result:ImageRecord[]=[];
  const walk=(blocks:unknown,callId:string|null,depth=0)=>{
    if(depth>2)return;
    for(const raw of arr(blocks)){
      const b=obj(raw);
      if(b.type==='tool_result'){walk(b.content,str(b.tool_use_id)??callId,depth+1);continue;}
      let rawData:string|undefined,mime:string|undefined;
      if(b.type==='image'){
        const s=obj(b.source);
        if(s.type==='base64'){rawData=str(s.data);mime=str(s.media_type);}
        else if(!b.source){rawData=str(b.data);mime=str(b.mimeType);}
      }else if(b.type==='input_image'){
        const match=/^data:(image\/(?:png|jpeg|gif|webp));base64,([A-Za-z0-9+/=]+)$/.exec(str(b.image_url)??'');
        if(match){mime=match[1];rawData=match[2];}
      }
      if(!rawData||rawData.length>Math.ceil(MAX_IMAGE_BYTES/3)*4||rawData.length%4!==0||
        !/^[A-Za-z0-9+/]+={0,2}$/.test(rawData))continue;
      const data=Buffer.from(rawData,'base64'),detected=mimeOf(data);
      if(!detected||detected!==mime||data.length>MAX_IMAGE_BYTES||data.toString('base64')!==rawData)continue;
      const ref:MediaRef={index:result.length,sha256:createHash('sha256').update(data).digest('hex'),mime:detected,bytes:data.length};
      result.push({ref,data:rawData,call_id:callId});
    }
  };
  if(format==='claude'){
    if(r.isSidechain||r.isMeta||r.promptSource==='system'||!['user','assistant'].includes(String(r.type)))return result;
    if(!['user','assistant'].includes(String(m.role)))return result;
    walk(m.content,null);
  }else if(isTreeRuntime(format)&&r.type==='message'&&['user','assistant','toolResult'].includes(String(m.role))){
    walk(m.content,str(m.toolCallId)??null);
  }else if(format==='grok'&&(r.method==='session/update'||r.method==='_x.ai/session/update')){
    const u=obj(obj(r.params).update);
    if(u.sessionUpdate==='user_message_chunk')walk([u.content],null);
  }else if(format==='codex'&&r.type==='response_item'){
    if(p.type==='message'&&['user','assistant'].includes(String(p.role)))walk(p.content,null);
    else if(p.type==='function_call_output'||p.type==='custom_tool_call_output')walk(p.output,str(p.call_id)??null);
  }
  return result;
}
