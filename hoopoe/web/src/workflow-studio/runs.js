import { call, escape as h, newKey } from './api.js';

const STATUS = { running: ['运行中', 'blue'], succeeded: ['完成', 'green'], failed: ['已停止', 'red'], cancelled: ['已取消', 'muted'] };
const WAITS = { approval: '等待审批', time: '等待观察窗口', child: '子运行进行中', unknown: '结果待核实' };
const NODE = { pending: '未开始', running: '执行中', waiting: '等待', unknown: '结果未知', succeeded: '完成', skipped: '跳过', failed: '失败', cancelled: '已取消' };
const time = at => new Date(at).toLocaleString('zh-CN', { hour12: false });
const shown = v => typeof v === 'string' ? v : JSON.stringify(v);
export const mode = m => `<span class="pill ${m === 'real' ? 'amber' : 'muted'}">${m === 'real' ? '真实运行' : '模拟'}</span>`;
export const state = r => { const s = STATUS[r.status]; return `<span class="pill ${r.status === 'running' && r.waiting && r.waiting !== 'time' ? 'amber' : s[1]}">${(r.status === 'running' && WAITS[r.waiting]) || s[0]}</span>`; };
const open = r => r.status === 'running' || Object.values(r.nodes).some(n => n.operationId && ['running', 'unknown'].includes(n.status));

/** Shows one run and keeps it current. Returns a function that stops. */
export function watch(box, id, changed = () => {}) {
  let live = true, timer, last = '', trail = [id];
  const stop = () => { live = false; clearTimeout(timer); };
  const act = async (path, body) => { box.querySelectorAll('button').forEach(b => { b.disabled = true; }); try { draw(await call(`workflow/runs/${trail.at(-1)}/${path}`, body)); changed(); } catch (e) { last = ''; await read(); note(e.message); } };
  const note = text => { const p = box.querySelector('[data-note]'); if (p) p.textContent = text; };
  async function read() {
    clearTimeout(timer);
    let run;
    try { run = await call('workflow/runs/' + trail.at(-1)); } catch (e) { if (live) { note(e.message); if (!last) box.textContent = e.message; timer = setTimeout(read, 5000); } return; }
    if (!live || run.id !== trail.at(-1)) return;
    draw(run);
    if (open(run)) timer = setTimeout(read, 1500);
  }
  function draw(run) {
    if (!live) return;
    const now = JSON.stringify(run);
    if (now === last) return;
    last = now;
    const titles = Object.fromEntries(run.definition.nodes.map(n => [n.id, n])), at = run.nodes[run.at], waiting = run.status === 'running' ? at.waits ?? (at.status === 'unknown' ? 'unknown' : null) : null;
    const contract = run.catalog[titles[run.at].call];
    box.innerHTML = `<div class="row wrap">${trail.length > 1 ? '<button data-back>‹ 返回父运行</button>' : ''}<h3>${h(run.title)}</h3>${mode(run.mode)}${state({ status: run.status, waiting })}<span class="push"></span>
      ${run.retry ? `<button data-retry>从「${h(titles[run.retry].title)}」重试</button>` : ''}${run.status === 'running' && !run.parent ? '<button data-cancel>取消运行</button>' : ''}</div>
      <p class="hint mono">${h(run.workflow)} · ${h(run.id)}</p>${run.note ? `<p>${h(run.note)}</p>` : ''}
      ${waiting === 'approval' ? `<div class="note approval"><b>${h(titles[run.at].title)}</b><p>批准后${run.mode === 'real' ? '会真实执行后面的步骤' : '继续模拟'}。批准的是下面这些内容：</p><dl>${Object.entries(at.subject).map(([k, v]) => `<div><dt>${h(k)}</dt><dd>${h(shown(v))}</dd></div>`).join('') || '<div><dd>没有绑定内容</dd></div>'}</dl>
        ${at.until ? `<p class="hint">${h(time(at.until))} 过期</p>` : ''}<div class="row"><button class="primary" data-decide="approve">批准</button><button data-decide="reject">拒绝</button></div></div>` : ''}
      ${waiting === 'unknown' ? `<form class="note" data-resolve><b>${h(titles[run.at].title)}：不知道是否已生效</b><p>系统会继续核对，不会重复执行。你也可以去外部平台确认后填写：</p><label class="label">你核实到了什么<input name="evidence" required maxlength="2000"></label>
        ${Object.entries(contract.out).map(([k, type]) => `<label class="label">${h(k)}（${h(type)}，已生效时填写）<input name="out.${h(k)}"></label>`).join('')}<div class="row"><button class="primary" value="yes">已生效，继续</button><button value="no">没有生效</button></div></form>` : ''}
      <p role="status" class="hint" data-note></p>
      <div class="runnodes">${run.definition.nodes.filter(n => run.nodes[n.id].status !== 'pending').map(n => { const s = run.nodes[n.id]; return `<div class="runnode" data-state="${s.status}"><b>${h(n.title)}</b><span>${NODE[s.status]}${s.waits === 'time' ? '到 ' + h(time(s.until)) : ''}${s.note ? ' · ' + h(s.note) : ''}</span>${s.childRun ? `<button data-child="${s.childRun}">查看子运行</button>` : ''}
        ${s.outputs && Object.keys(s.outputs).length ? `<details><summary>结果</summary><pre>${h(JSON.stringify(s.outputs, null, 2))}</pre></details>` : ''}</div>`; }).join('')}</div>
      <details><summary>事件记录（${run.trail.length}）</summary>${run.trail.map((e, i) => `<div class="event"><div class="idx">${i + 1}</div><div>${h(e.text)}<p>${h(time(e.at))}</p></div></div>`).join('')}</details>`;
    const on = (sel, f) => box.querySelectorAll(sel).forEach(b => { b.onclick = () => f(b); });
    on('[data-decide]', b => act('decide', { node: run.at, attempt: at.attempt, decision: b.dataset.decide }));
    on('[data-cancel]', () => act('cancel', {})); on('[data-retry]', () => act('retry', {}));
    on('[data-child]', b => { trail.push(b.dataset.child); last = ''; void read(); }); on('[data-back]', () => { trail.pop(); last = ''; void read(); });
    const form = box.querySelector('[data-resolve]');
    if (form) form.onsubmit = event => {
      event.preventDefault();
      const took = event.submitter?.value === 'yes', data = new FormData(form), outputs = {};
      try { if (took) for (const [k, type] of Object.entries(contract.out)) { const raw = String(data.get('out.' + k)).trim(); outputs[k] = ['Receipt', 'Measurements'].includes(type) ? JSON.parse(raw || '{}') : raw; } } catch { note('Receipt 和 Measurements 需要填写 JSON'); return; }
      void act('resolve', { node: run.at, took, evidence: data.get('evidence'), ...(took ? { outputs } : {}) });
    };
  }
  box.textContent = '正在读取…';
  void read();
  return stop;
}

/** Asks for the inputs, says what will really happen, and starts one run however often it is clicked. */
export function startReal(version, definition, { ops, ready }, started) {
  const dialog = document.getElementById('startRun'), key = newKey(), reach = new Set();
  // Built from the page's catalog; the service checks every op again, also those inside other workflows.
  for (const n of definition.nodes) if (!ops[n.call]?.workflow && !/^(control\.|tool\.report@)/.test(n.call)) reach.add(n.call);
  const missing = [...reach].filter(k => !ready.includes(k));
  dialog.innerHTML = `<form method="dialog"><div class="row"><h2>真实运行 ${h(definition.title)}</h2><span class="push"></span><button value="close" aria-label="关闭" formnovalidate>×</button></div><p class="hint mono">${h(version)}</p>
    ${Object.entries(definition.inputs).map(([k, f]) => `<label class="label">${h(k)}（${h(f.type)}）<input name="${h(k)}" value="${h(f.default ?? '')}" required></label>`).join('')}
    <p>会真实执行：${[...reach].map(k => h(ops[k]?.title ?? k)).join('、') || '没有外部操作'}${definition.nodes.some(n => ops[n.call]?.workflow) ? '，以及子 Workflow 里的操作' : ''}。</p>
    ${missing.length ? `<p class="note">这些 op 还没有适配器，不能真实运行：${missing.map(h).join('、')}。见「集成与 API」。</p>` : ''}<p role="status" data-note></p>
    <div class="row"><button type="button" class="primary" data-go ${missing.length ? 'disabled' : ''}>开始真实运行</button></div></form>`;
  const form = dialog.querySelector('form'), go = dialog.querySelector('[data-go]');
  go.onclick = async () => {
    if (!form.reportValidity()) return;
    go.disabled = true;
    try { const run = await call('workflow/runs', { workflow: version, mode: 'real', key, inputs: Object.fromEntries(Object.keys(definition.inputs).map(k => [k, form.elements.namedItem(k).value])) }); dialog.close(); started(run); }
    catch (e) { dialog.querySelector('[data-note]').textContent = e.message; go.disabled = false; }
  };
  dialog.showModal();
}
