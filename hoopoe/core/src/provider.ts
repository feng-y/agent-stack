import { randomUUID } from 'node:crypto';
import { constants } from 'node:fs';
import { lstat, mkdir, open, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { request as httpRequest } from 'node:http';
import { join } from 'node:path';

const protocols = ['responses','anthropic','chat','gemini'];
const validModel = (id: unknown): id is string => typeof id === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9._:/@+\[\]-]{0,159}$/.test(id);
const validToken = (key: string) => /^[!-~]{1,4096}$/.test(key);

function endpoint(url: string, protocol: string) {
  const base = URL.parse(url);
  if (!base || !/^https?:\/\//i.test(url) || /[\\?#@\s\x00-\x1f]/.test(url) ||
      (base.protocol !== 'https:' && !['localhost','127.0.0.1','[::1]'].includes(base.hostname))) return '';
  let path = base.pathname.replace(/\/+$/, '').replace(/\/(chat\/completions|responses|messages|models(?:\/[^/]+:generateContent)?)$/, '');
  if (protocol === 'anthropic') path = path.replace(/\/(v1|v1beta)$/, '');
  else if (protocol === 'gemini') path = path.replace(/\/v1$/, '/v1beta') || '/v1beta';
  else path = path.replace(/\/v1beta$/, '/v1') || '/v1';
  return base.origin + path;
}

async function readJSON(stream: AsyncIterable<Uint8Array>) {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of stream) {
    if ((size += chunk.length) > 2*1024*1024) throw Error();
    chunks.push(Buffer.from(chunk));
  }
  return JSON.parse(Buffer.concat(chunks).toString());
}

// Magpie's admin API accepts authenticated server clients only.
function saveToMagpie(port:number, admin:string, body:unknown) {
  return new Promise<{providers:{name:string}[]}>((resolve,reject) => {
    const req = httpRequest({host:'127.0.0.1', port, path:'/v1/magpie/admin/provider/save', method:'POST',
      headers:{authorization:'Bearer '+admin,'content-type':'application/json'}, signal:AbortSignal.timeout(9500)}, res => {
      if (res.statusCode !== 200) { res.destroy(); reject(Error(String(res.statusCode))); return; }
      readJSON(res).then(resolve,reject);
    });
    req.on('error',reject);
    req.end(JSON.stringify(body));
  });
}

async function request(url: string, headers: Record<string,string>, body?: unknown, timeout=8500) {
  const res = await fetch(url, {method:body ? 'POST' : 'GET', headers:{...headers,'content-type':'application/json'},
    body:body ? JSON.stringify(body) : undefined, redirect:'error', signal:AbortSignal.timeout(timeout)});
  if (!res.ok || !res.body) { await res.body?.cancel(); throw Error(String(res.status)); }
  return readJSON(res.body);
}

async function probe(url: string, key: string, api: string, model: string, list = false) {
  const base = endpoint(url,api), google = api === 'gemini', messages = api === 'anthropic';
  const headers: Record<string,string> = google ? {'x-goog-api-key':key} : messages ?
    {'x-api-key':key,'anthropic-version':'2023-06-01'} : {authorization:'Bearer '+key};
  if (list) {
    const data = await request(base + (messages ? '/v1/models' : '/models'),headers,undefined,2500);
    const rows = google ? data.models : data.data;
    if (!Array.isArray(rows)) throw Error();
    const ids = rows.map(row => google ? row?.name?.replace(/^models\//,'') : row?.id);
    return [...new Set(ids.filter(id => validModel(id) && !id.includes(key)))].slice(0,100);
  }
  const text = 'Reply OK';
  const path = google ? '/models/'+encodeURIComponent(model)+':generateContent' :
    messages ? '/v1/messages' : api === 'responses' ? '/responses' : '/chat/completions';
  const body = google ? {contents:[{parts:[{text}]}], generationConfig:{maxOutputTokens:8}} :
    api === 'responses' ? {model,input:text,max_output_tokens:16,store:false} :
    {model,messages:[{role:'user',content:text}],max_tokens:8};
  const result = await request(base+path,headers,body);
  const output = google ? result.candidates : messages ? result.content : api === 'responses' ? result.output : result.choices;
  if (!Array.isArray(output) || !output.length || result.error || result.status === 'failed') throw Error();
}

type Config = {url:string; kind:string; models:string[]; revision:string; credential:string; retired?:boolean};
async function savedKey(dir:string, file:string) {
  if (!/^token(-[a-f0-9-]{36})?$/.test(file)) throw Error();
  const fd = await open(join(dir,file),constants.O_RDONLY|constants.O_NOFOLLOW|constants.O_NONBLOCK);
  try {
    const info = await fd.stat();
    if (!info.isFile() || info.uid !== process.getuid?.() || info.mode & 0o077 || info.size > 4096) throw Error();
    return await fd.readFile('utf8');
  } finally { await fd.close(); }
}

export async function providerAction(catalog:string, input:Record<string,string>) {
  const {action='save', name='', protocol='', url='', models='', expect='', admin=''} = input;
  const editing = !!expect, removing = action === 'delete';
  if ((editing || removing || action === 'save') && !/^[a-z][a-z0-9_-]{0,23}$/.test(name))
    return {error:'名称用小写字母开头，可含数字、- 和 _，最多 24 个字符。'};
  if (!['save','list','test','detect','delete'].includes(action)) return {error:'未知操作。'};
  const dir = join(catalog,'.providers',name), file = join(dir,'config.json');
  let old: Config | undefined;
  if (editing || removing) {
    try { old = JSON.parse(await readFile(file,'utf8')); } catch { /* missing or corrupt */ }
    if (!old || old.retired || !expect || old.revision !== expect) return {error:'配置已变更，请刷新后重试。'};
  }
  const revision = randomUUID();
  async function publish(config:Config) {
    const tmp = join(dir,'.config-'+revision);
    await writeFile(tmp,JSON.stringify(config),{mode:0o600,flag:'wx'});
    await rename(tmp,file);
  }
  if (removing && old) {
    // Runtime records pin credentials independently of the editable model list.
    await publish({...old,revision,retired:true});
    return {removed:name};
  }
  if (!protocols.includes(protocol)) return {error:'请选择协议。'};
  const base = endpoint(url,protocol);
  if (!base) return {error:'请填写 HTTPS Base URL。仅本机允许 HTTP。URL 不能含凭据、查询参数或片段。'};
  const kind = protocol === 'responses' ? 'codex' : protocol === 'anthropic' ? 'claude-code' : '';
  let token = input.token || '';
  if (!token && old) {
    if (base !== old.url || kind !== old.kind || action === 'detect') return {error:'更换地址、协议或检测协议时请重新输入 Token。'};
    try { token = await savedKey(dir,old.credential); }
    catch { return {error:'已保存的 Token 不可用，请重新输入。'}; }
  }
  if (!validToken(token)) return {error:'请填写有效的 Token。'};
  const ids = [...new Set(models.trim().split(/[,，\s]+/).filter(Boolean))];
  if (action === 'detect' && !ids.length) {
    const listed = await probe(url,token,protocol,'',true).catch(() => undefined);
    if (listed?.length) ids.push(listed[0]!);
  }
  if (action !== 'list' && (!ids.length || ids.length > 100 || !ids.every(validModel)))
    return {error:'请填写 1 至 100 个模型 ID，多个模型用逗号分隔。'};
  const model = ids[0]!;
  if (action === 'detect') {
    const checks = await Promise.allSettled(protocols.map(api => probe(url,token,api,model)));
    return {protocols:protocols.filter((_,i) => checks[i]?.status === 'fulfilled')};
  }
  try {
    if (action === 'list') return {models:await probe(url,token,protocol,'',true)};
    if (action === 'test') { await probe(url,token,protocol,model); return {tested:model}; }
  } catch (e) {
    const status = e instanceof Error && /^\d{3}$/.test(e.message) ? ' HTTP '+e.message : '';
    return {error:action === 'list' ? '获取模型失败'+status+'，可手动填写模型 ID。' : '连接测试失败'+status+'，请核对地址、协议、Token 和模型。'};
  }
  if (admin || !kind) {
    if (old || !validToken(admin)) return {error:'此协议需要通过 Magpie 保存，请填写 Magpie 管理密钥。'};
    try {
      const {port} = JSON.parse(await readFile(join(catalog,'.magpie-gateway.json'),'utf8'));
      if (!Number.isInteger(port) || port<1 || port>65535) throw Error();
      const gateway = 'http://127.0.0.1:'+port;
      if ((await request(gateway+'/api/hello',{},undefined,1500)).name !== 'magpie') throw Error();
      const result = await saveToMagpie(port,admin,
        {new:true,id:name,name,key:token,[protocol]:base,baseAPI:protocol,models:ids});
      if (!Array.isArray(result.providers) || !result.providers.some((p:{name:string}) => p.name===name)) throw Error();
      return {saved:name};
    } catch { return {error:'无法确认 Magpie 是否已保存。请核对管理权限并刷新模型列表。'}; }
  }
  const root = join(catalog,'.providers');
  await mkdir(root,{recursive:true,mode:0o700});
  const info = await lstat(root);
  if (!info.isDirectory() || info.uid !== process.getuid?.() || info.mode & 0o077) return {error:'Provider 目录权限异常。'};
  if (!old) {
    try { await mkdir(dir,{mode:0o700}); }
    catch { return {error:'名称已使用或目录不可写，请换一个名称。'}; }
  }
  const credential = !old ? 'token' : input.token ? 'token-'+revision : old.credential;
  try {
    if (input.token) await writeFile(join(dir,credential),token,{mode:0o600,flag:'wx'});
    await publish({url:base,kind,models:ids,revision,credential});
    return {saved:name};
  } catch (e) {
    if (!old) await rm(dir,{recursive:true,force:true});
    throw e;
  }
}
