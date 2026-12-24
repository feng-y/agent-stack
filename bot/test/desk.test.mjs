import assert from 'node:assert/strict';
import { test } from 'node:test';
import { join } from 'node:path';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { BotDesk, fitInput, readAnswer } from '../dist/index.js';

const runtimes = [{ id: 'native:claude-code', agent: 'claude', program: '/c', models: ['opus'] }, { id: 'native:codex', agent: 'codex', program: '/x', models: [] }];
const mine = { id: '', name: '写作', role: '帮我改稿', choice: 'native:codex', model: '', paused: false, expect: '' };
async function desk(t) {
  const root = await mkdtemp(join(tmpdir(), 'bot-desk-')), w = { seen: [], say: { message: '好' } };
  const store = new SqliteDocumentStore(join(root, 'bot.sqlite'));
  t.after(async () => { store.close(); await rm(root, { recursive: true, force: true }); });
  w.desk = new BotDesk(store, root, { 'workflow-bot': { name: 'Workflow Bot', role: 'plan' } }, r => ({ check() {}, async turn(x) {
    w.seen.push({ program: r.program, model: x.bot.launch?.model, role: x.instructions, notes: x.data.notes, input: JSON.parse(x.data.work.text) });
    if (w.say === null) throw Error('lost'); return { thread: 't-' + x.key, kind: 'reply', text: typeof w.say === 'string' ? w.say : JSON.stringify(w.say) }; } }));
  return w;
}

test('a person makes a Bot, talks to it, it remembers, and an older page cannot overwrite it', async t => {
  const w = await desk(t), { desk: d } = w, made = await d.save(mine, runtimes);
  assert.deepEqual((await d.list()).map(b => [b.name, b.builtin]), [['Workflow Bot', true], ['写作', false]]);
  assert.deepEqual([made.role, made.agent, made.editable], ['帮我改稿', 'codex', true]);
  w.say = { message: '你好', remember: ['标题不用感叹号', 1, ' '] };
  const ask = { request: 'request-1', text: '早', history: ['旧'] }, said = await d.chat(made.id, ask, runtimes);
  assert.deepEqual([said.message, said.remembered.map(n => n.text)], ['你好', ['标题不用感叹号']]);
  assert.deepEqual((await d.chat(made.id, ask, runtimes)).remembered, []); assert.equal(w.seen.length, 1, 'the same request is one turn');
  await d.chat(made.id, { ...ask, request: 'request-2' }, runtimes);
  assert.deepEqual([w.seen[1].notes, w.seen[1].program, w.seen[1].input.message, w.seen[1].input.history], [['标题不用感叹号'], '/x', '早', ['旧']]);
  const changed = await d.save({ ...mine, id: made.id, name: '二号', expect: made.version }, runtimes);
  assert.deepEqual([changed.name, changed.notes.length], ['二号', 1]);
  await assert.rejects(d.save({ ...mine, id: made.id, expect: made.version }, runtimes), { status: 409 });
  await d.save({ ...mine, id: made.id, paused: true, expect: changed.version }, runtimes);
  await assert.rejects(d.chat(made.id, { ...ask, request: 'request-3' }, runtimes), /已停用/);
});

test('one lost turn does not block the next, and plain words change nothing', async t => {
  const w = await desk(t), { id } = await w.desk.save(mine, runtimes), ask = (request, text = 'x') => w.desk.chat(id, { request, text, history: [] }, runtimes);
  w.say = null; await assert.rejects(ask('request-1'), { status: 503 });
  w.say = '随便说说'; assert.deepEqual(await ask('request-2'), { message: '随便说说', remembered: [] });
});

test('a built-in Bot keeps its role and memory whatever runs it; its model is chosen for each turn', async t => {
  const w = await desk(t), { desk: d } = w;
  await d.remember('workflow-bot', 'request-1', '先发 X');
  await d.turn('workflow-bot', 'request-2', '{}', d.choose(runtimes, 'native:claude-code', 'opus'), 'opus');
  await d.turn('workflow-bot', 'request-3', '{}', d.choose(runtimes, 'native:codex', ''));
  assert.deepEqual(w.seen.map(s => [s.program, s.model, s.role, s.notes]), [['/c', 'opus', 'plan', ['先发 X']], ['/x', undefined, 'plan', ['先发 X']]]);
  const { notes } = await d.read('workflow-bot'); assert.deepEqual((await d.forget('workflow-bot', notes[0].id)).notes, []);
  await assert.rejects(d.save({ ...mine, id: 'workflow-bot', expect: 'x' }, runtimes), /不能在这里修改/);
  await assert.rejects(d.chat('workflow-bot', { request: 'request-4', text: 'x', history: [] }, runtimes), /所属的应用/);
});

test('bad input is refused, a missing Runtime is not replaced, and old history gives way', async t => {
  const { desk: d } = await desk(t);
  for (const bad of [{ name: ' ' }, { role: '' }, { role: '长'.repeat(3000) }, { choice: '' }]) await assert.rejects(d.save({ ...mine, ...bad }, runtimes), { status: 400 });
  assert.throws(() => d.choose(runtimes, 'native:pi', ''), /已不可用/); assert.throws(() => d.choose(runtimes, 'native:claude-code', 'gone'), /已不可用/);
  await assert.rejects(d.read('constructor'), { status: 404 }); await assert.rejects(d.remember('none', 'request-1', 'x'), { status: 404 });
  assert.deepEqual(JSON.parse(fitInput({ a: 'y'.repeat(20000) }, ['旧'.repeat(3000), '新'.repeat(3000)])).history.map(h => h[0]), ['新']);
  assert.throws(() => fitInput({ a: 'y'.repeat(33000) }, []), /太长/); assert.equal(readAnswer('```json\n{"message":"a"}\n```').message, 'a');
});
