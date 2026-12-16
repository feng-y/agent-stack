import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { once } from 'node:events';
import { spawn } from 'node:child_process';

// Exercises the real Claude executable with a deterministic local provider;
// no credentials, network model, or writable tool is needed.
const received = [];
let failure;
const server = createServer(async (req, res) => {
  if (req.method !== 'POST' || req.url.split('?')[0] !== '/v1/messages') {
    res.writeHead(404).end(); return;
  }
  try {
    const chunks = [];
    for await (const piece of req) chunks.push(piece);
    const request = JSON.parse(Buffer.concat(chunks));
    assert.deepEqual(request.tools?.map(tool => tool.name), ['StructuredOutput']);
    const messages = request.messages.filter(m => m.role === 'user');
    const history = JSON.stringify(messages);
    const origin = history.match(/ORIGIN_[0-9a-f-]+/)?.[0];
    const answer = history.match(/ANSWER_[0-9a-f-]+/)?.[0];
    const isolated = /ISOLATED_OK/.test(history);
    assert.ok((origin && !isolated) || (isolated && !origin && !answer));
    received.push(answer ? 'resumed' : isolated ? 'isolated' : 'asked');
    const result = answer ? { kind:'reply',text:origin+' '+answer } :
      isolated ? { kind:'reply',text:'ISOLATED_OK' } : { kind:'ask',text:'What is the value?' };
    const content = {type:'tool_use',id:'toolu_fixture',name:'StructuredOutput',input:result};
    const usage = {input_tokens:9,output_tokens:4,cache_creation_input_tokens:0,cache_read_input_tokens:0};
    const message = {id:'msg_loopback',type:'message',role:'assistant',model:request.model,content:[],stop_reason:null,
      stop_sequence:null,usage};
    if (!request.stream) {
      res.writeHead(200,{'content-type':'application/json'}).end(JSON.stringify({...message,content:[content],stop_reason:'tool_use'}));
      return;
    }
    res.writeHead(200,{'content-type':'text/event-stream'});
    const emit = (type, payload={}) => res.write('event: '+type+'\ndata: '+JSON.stringify({type,...payload})+'\n\n');
    emit('message_start',{message});
    emit('content_block_start',{index:0,content_block:{...content,input:{}}});
    emit('content_block_delta',{index:0,delta:{type:'input_json_delta',partial_json:JSON.stringify(result)}});
    emit('content_block_stop',{index:0});
    emit('message_delta',{delta:{stop_reason:'tool_use',stop_sequence:null},usage});
    emit('message_stop'); res.end();
  } catch (error) {
    failure = error;
    res.writeHead(400).end();
  }
});
try {
  server.listen(0,'127.0.0.1');
  await once(server,'listening');
  const env = {...process.env,BOT_ACCEPTANCE_AGENT:'claude',BOT_ACCEPTANCE_MODEL:'claude-sonnet-4-6',
    ANTHROPIC_BASE_URL:'http://127.0.0.1:'+server.address().port,ANTHROPIC_API_KEY:'local-fixture-not-a-secret',
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC:'1',CLAUDE_CODE_SIMPLE:'0',
  };
  for (const key of ['ANTHROPIC_AUTH_TOKEN','CLAUDE_CODE_OAUTH_TOKEN','CLAUDE_CODE_USE_BEDROCK',
    'CLAUDE_CODE_USE_VERTEX','CLAUDE_CODE_USE_FOUNDRY']) delete env[key];
  const child = spawn(process.execPath,['--test',new URL('./real-runtime.mjs',import.meta.url).pathname],{
    env,stdio:'inherit',signal:AbortSignal.timeout(180_000),
  });
  const [code] = await once(child,'close');
  if (failure) throw failure;
  assert.equal(code,0);
  assert.deepEqual(received,['asked','isolated','resumed']);
  console.log('Real Claude executable: 3/3 expected provider calls, no fourth call on replay.');
} finally { server.close(); }
