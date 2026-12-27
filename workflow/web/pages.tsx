import type { Definition } from '../src/definition.ts';
import type { Saved } from '../src/types.ts';
import type { Known } from './api.ts';
import { inputsOf, outputsOf } from './graph.tsx';
import { templates, type TemplateKey } from './templates.ts';

export function LibraryPage({ saved, installed, onInstalled, onTemplate, onOpen, onRun, onRemove }: { saved: Saved[]; installed: Definition[]; onInstalled: (draft: Definition) => void; onRemove: (saved: Saved) => void; onTemplate: (key: TemplateKey) => void; onOpen: (saved: Saved) => void; onRun: (saved: Saved, version: number) => void }) {
  return <div className="pad"><h2 className="sectiontitle">我的流程</h2>
    {saved.length ? <div className="grid">{saved.map(s => <div key={s.id} className="card"><h2>{s.draft.title}</h2><p className="hint">{s.draft.description}</p><p className="hint mono">{s.id}</p><div className="cardfooter"><span className={'pill ' + (s.versions.length ? 'green' : 'muted')}>{s.versions.length ? `默认 v${s.default} · 共 ${s.versions.length} 个版本` : '只有草稿'}</span><span className="push"/><button type="button" className="quiet" onClick={() => onRemove(s)}>删除</button>{s.default !== null && <button type="button" onClick={() => onRun(s, s.default!)}>真实运行</button>}<button type="button" onClick={() => onOpen(s)}>打开</button></div></div>)}</div>
      : <p className="hint">还没有保存的流程。新建一个，生成后点「保存」。</p>}
    <h2 className="sectiontitle">模板</h2><div className="grid">{installed.map(draft => <div key={draft.id} className="card">
      <h2>{draft.title}</h2><p className="hint">{draft.description}</p>
      <div className="cardfooter"><button type="button" onClick={() => onInstalled(draft)}>用这个模板</button></div>
    </div>)}{(Object.keys(templates) as TemplateKey[]).map(k => <div key={k} className="card"><h2>{templates[k].title}</h2><p className="hint">{templates[k].description}</p><div className="cardfooter"><span className="pill muted">{templates[k].nodes.length} 步</span><span className="push"/><button type="button" onClick={() => onTemplate(k)}>用这个模板</button></div></div>)}</div></div>;
}

/** `apiPrefix` is where the host serves the routes listed here. */
export function IntegrationPage({ known, apiPrefix }: { known: Known; apiPrefix: string }) {
  const own = Object.keys(known.ops).filter(k => !known.ops[k]!.workflow && !/^(control\.|tool\.report@)/.test(k));
  return <div className="pad"><div className="card"><h3>能真实执行的步骤</h3><p className="hint">没有接上平台的步骤只能模拟。确认、等待这类步骤不需要接平台。</p>{known.problem && <p className="note">{known.problem}</p>}
    <div className="tablewrap"><table className="table"><thead><tr><th>步骤</th><th>输入</th><th>输出</th><th>状态</th></tr></thead><tbody>{own.map(k => <tr key={k}><td>{known.ops[k]!.title}<br/><small className="mono">{k}</small></td><td>{inputsOf(k, known.ops)}</td><td>{outputsOf(k, known.ops)}</td><td><span className={'pill ' + (known.ready.includes(k) ? 'green' : 'muted')}>{known.ready.includes(k) ? '可真实执行' : '只能模拟'}</span></td></tr>)}</tbody></table></div></div>
    <div className="grid two gap-15"><div className="card"><h3>配置适配器</h3><p>在 Core 的 Thread 目录下写 <code>.workflow/ops.json</code>，保存后立即生效：</p><pre>{`{"ops": {
  "release.order@1": {"command": ["/abs/path/order-adapter"]},
  "my.notify@1": {"command": ["/abs/path/notify"],
    "title": "发通知", "in": {"text": "string"}, "out": {"receipt": "Receipt"}}
}}`}</pre><p className="hint">内置 op 只需要 command；新 op 要写明输入输出。</p></div><div className="card"><h3>适配器怎么写</h3><pre>{`stdin:  {"operationId", "op", "args"}
argv:   execute  或  status

execute 输出：
  {"status": "confirmed", "outputs": {…}}
  {"status": "failed", "error": "…"}   确定没有生效
  {"status": "running"}                还在执行，之后用 status 查
status 另外可以输出：
  {"status": "absent"}                 确定没有收到`}</pre><p className="hint">超时、崩溃或看不懂的输出都按「结果未知」处理：先用 status 核对，不会直接重做。同一个 operationId 只能生效一次。</p></div><div className="card"><h3>API</h3><pre>{`GET  catalog · definitions · definitions/{id}
POST definitions               {definition, expect}
POST definitions/{id}/publish  {expect}
POST runs   {workflow: "id@v1", mode: "real",
             inputs, key, correlation}
GET  runs · runs/{id}
POST runs/{id}/decide          {node, attempt, decision}
POST runs/{id}/cancel · retry · resolve`}</pre><p className="hint">前缀 <code>{apiPrefix}</code>，需要登录。同一个 key 只会启动一个运行。</p></div></div></div>;
}
