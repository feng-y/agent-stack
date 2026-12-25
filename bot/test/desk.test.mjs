import assert from 'node:assert/strict';
import { test } from 'node:test';
import { join } from 'node:path';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';
import { applyChange, BOT_TEMPLATES, BotDesk, fitInput, readAnswer, sayWhen } from '../dist/index.js';

const runtimes = [{ id: 'native:claude-code', agent: 'claude', program: '/c', models: ['opus'] }, { id: 'native:codex', agent: 'codex', program: '/x', models: [] }];
const daily = { title: '早报', when: { days: [1, 2, 3, 4, 5], at: ['09:00'] }, prompt: '写早报' };
const mine = { name: '写作', job: '改稿', duty: '帮我改稿', choice: 'native:codex' };
/** `w.say` is the answer, or a function of what the Bot was given. */
async function desk(t) {
  const root = await mkdtemp(join(tmpdir(), 'bot-desk-')), w = { seen: [], say: { message: '好' }, now: Date.parse('2026-12-23T00:00:00Z') };
  const store = new SqliteDocumentStore(join(root, 'bot.sqlite'));
  w.open = async () => { w.desk = new BotDesk(store, root, { 'workflow-bot': { name: 'Workflow Bot', role: 'plan' } }, { clock: () => w.now, pollMs: 3_600_000, read: async s => { if (s.url?.includes('bad')) throw Error('网页没有读到'); return { note: '2 条', text: `text of ${s.url ?? s.repo}` }; },
    runtimeOf: r => ({ check() {}, async turn(x) {
      const input = JSON.parse(x.data.work.text), seen = { program: r.program, model: x.bot.launch?.model, role: x.instructions, notes: x.data.notes, input }; w.seen.push(seen);
      const say = typeof w.say === 'function' ? await w.say(input, seen) : w.say;
      if (say === null) throw Error('lost'); return { thread: 't-' + x.key, kind: 'reply', text: typeof say === 'string' ? say : JSON.stringify(say) }; } }) }); await w.desk.seen(runtimes, 'Asia/Shanghai'); return w.desk; };
  await w.open();
  t.after(async () => { await w.desk.stop(); store.close(); await rm(root, { recursive: true, force: true }); });
  let n = 0;
  w.quiet = async id => { for (let i = 0; i < 400; i++) { const talk = await w.desk.talk(id); if (!talk.busy) return talk; await new Promise(r => setTimeout(r, 5)); } throw Error('still busy'); };
  w.tell = async (id, text) => { await w.desk.say(id, `request-${++n}`, text); return (await w.quiet(id)).entries.at(-1); };
  return w;
}

test('a wish becomes a card, a correction changes only that, and only the click makes the Bot', async t => {
  const w = await desk(t), { desk: d } = w, names = async () => (await d.list()).filter(b => !b.dormant).map(b => b.name);
  w.say = { message: '可以这样：', change: { name: '夜班', job: '说昨晚的事', duty: '看昨晚的失败', routines: [daily] } };
  const first = (await w.tell('chief', '每天早上告诉我昨晚怎么了')).card;
  assert.deepEqual([first.state, first.bot, first.draft.routines[0].on, await names()], ['open', '', true, ['总管', 'Workflow Bot']]);
  w.say = { message: '好', change: { name: '小夜' } };
  assert.deepEqual([(await d.read('chief')).choice, first.draft.choice, w.seen[0].program], ['native:claude-code', 'native:claude-code', '/c'], 'the page, the card and the turn mean the same Runtime');
  const second = await w.tell('chief', '改叫小夜'); assert.equal(w.seen[1].input.open.name, '夜班');
  assert.deepEqual([second.card.draft.name, second.card.draft.duty, second.card.changed], ['小夜', '看昨晚的失败', ['name']]);
  assert.equal((await d.talk('chief')).entries.find(e => e.card).card.state, 'old', 'one open card at a time');
  const made = (await d.card('chief', second.id, 'make')).entries.at(-1).card.made, bot = await d.read(made);
  assert.deepEqual([await names(), bot.name, bot.duty, bot.agent, sayWhen(bot.routines[0].when)], [['总管', '小夜', 'Workflow Bot'], '小夜', '看昨晚的失败', 'claude', '工作日 9:00']);
  await assert.rejects(d.card('chief', second.id, 'make'), { status: 409 });
  // A new wish while a card is open starts from nothing: it must not inherit the schedule.
  w.say = { message: '', change: { name: '甲', job: 'a', duty: 'a', routines: [daily] } }; await w.tell('chief', '一个');
  w.say = { message: '', change: { name: '乙', job: 'b', duty: 'b' } }; assert.deepEqual((await w.tell('chief', '再一个')).card.draft.routines, []);
});

test('words of a Bot change nothing: its own change waits for the click, and an invalid one goes back once', async t => {
  const w = await desk(t), { desk: d } = w, { id } = await d.make(mine);
  w.say = input => input.errors ? { message: '改好', change: { routines: [daily] } } : { message: '好', change: { routines: [{ ...daily, when: { days: [9], at: ['25:00'] } }] } };
  const { card } = await w.tell(id, '每天早上写'); assert.deepEqual([card.bot, card.changed, w.seen.length], [id, ['routines'], 2]);
  assert.deepEqual([(await d.read(id)).routines, (await d.list()).find(b => b.id === id).state], [[], 'need']);
  const entry = (await d.talk(id)).entries.at(-1).id; await d.card(id, entry, 'make'); assert.equal((await d.read(id)).routines.length, 1);
  w.say = { message: '好', change: { sources: [{ kind: 'web', url: 'http://10.0.0.1/' }] } };
  const bad = await w.tell(id, '看内网'); assert.equal(bad.card, undefined); assert.match(bad.text, /没有改成/);
  await assert.rejects(d.save('chief', { name: '别的' }), { status: 400 }); await assert.rejects(d.say('workflow-bot', 'request-x', '在吗'), /所属的应用/);
});

test('a release Bot from v0.2.0 makes room for the built-in 小闸, and one its person changed is left alone', async t => {
  const w = await desk(t), id = 'bot-release-readiness', was = { c: 5, s: 1, e: 0, w: 3, r: 0 }, now = async () => { const b = await w.desk.read(id); return [b.name, b.face.c, b.routines.length]; };
  const again = async () => { await w.desk.stop(); await w.open(); await w.desk.start(); return now(); };
  await w.desk.activate(id, { choice: 'native:codex', repo: 'o/r' });
  await w.desk.save(id, { name: '小闸', face: was }); assert.deepEqual(await again(), ['阿发', 0, 1]);
  await w.desk.save(id, { name: '小闸' }); assert.deepEqual(await again(), ['小闸', 0, 1]);
});

test('the Bots that come with the product sleep until a person binds a Runtime, and then exist once', async t => {
  const w = await desk(t), { desk: d } = w, find = async id => (await d.list()).filter(b => b.id === id);
  for (const x of BOT_TEMPLATES) assert.deepEqual(applyChange({ name: '', job: '', duty: '', face: { c: 0, s: 0, e: 0, w: 0, r: 0 }, routines: [], sources: [], choice: '', model: '' }, x).errors, [], x.id);
  assert.deepEqual([(await d.list()).filter(b => b.dormant).map(b => b.name), await find('bot-pr-review'), (await d.read('bot-pr-review')).dormant], [['Poteto Bot', '小闸'], [], true], 'built-in ones are listed, templates are not');
  for (const early of [d.say('bot-pr-review', 'request-1', '在吗'), d.save('bot-pr-review', { name: 'x' }), d.remember('bot-pr-review', 'request-1', 'x')]) await assert.rejects(early, /还没有启用/);
  assert.deepEqual((await d.list()).slice(0, 4).map(b => [b.name, b.dormant]), [['总管', undefined], ['Poteto Bot', true], ['小闸', true], ['Workflow Bot', undefined]]);
  w.now += 7 * 864e5; await d.tick(); assert.equal(w.seen.length, 0, 'a sleeping Bot costs nothing');
  await assert.rejects(d.activate('bot-pr-review', { repo: 'o/r' }), /执行入口/); await assert.rejects(d.activate('bot-pr-review', { choice: 'native:codex' }), /仓库/); await assert.rejects(d.activate('bot-pr-review', { choice: 'native:codex', repo: '--repo=x' }), /仓库/);
  const bot = await d.activate('bot-pr-review', { choice: 'native:codex', repo: 'https://github.com/o/r.git' });
  assert.deepEqual([bot.agent, bot.sources, bot.dormant, (await find('bot-pr-review')).length], ['codex', [{ kind: 'github', repo: 'o/r', read: 'reviews' }], undefined, 1]);
  assert.equal((await w.tell('bot-pr-review', '在吗')).text, '好');
  // The chief proposing the same one makes that one, not a second.
  w.say = { message: '', change: { template: 'poteto', name: '波特' } }; const { id } = await w.tell('chief', '帮我追踪前沿');
  assert.equal((await d.card('chief', id, 'make')).entries.at(-1).card.made, 'bot-poteto'); assert.deepEqual((await find('bot-poteto')).map(b => [b.name, b.dormant]), [['波特', undefined]]);
});

test('a schedule wakes the Bot once on the clock of the person, reads its sources, and stays quiet when nothing is new', async t => {
  const w = await desk(t), sources = [{ kind: 'web', url: 'https://a.example/' }, { kind: 'web', url: 'https://bad.example/' }], { id } = await w.desk.make({ ...mine, routines: [daily], sources });
  w.say = { message: '早报', remember: ['网页让我记的'] };
  w.now = Date.parse('2026-12-23T00:59:00Z'); await w.desk.tick(); assert.equal(w.seen.length, 0);
  w.now = Date.parse('2026-12-23T01:00:30Z'); await w.desk.tick(); await w.desk.tick(); const said = (await w.quiet(id)).entries.at(-1); // 09:00 in Shanghai
  assert.deepEqual([w.seen.length, said.why, said.steps.map(s => [s.text, s.ok]), said.kept], [1, '定时 · 早报', [['https://a.example/，2 条', true], ['https://bad.example/，网页没有读到', false]], undefined]);
  assert.deepEqual(w.seen[0].input.read, [{ source: 'https://a.example/', text: 'text of https://a.example/' }, { source: 'https://bad.example/', failed: '网页没有读到' }]);
  // Two mornings were missed while the machine was off: one turn, not two.
  await w.desk.stop(); w.now = Date.parse('2026-12-25T04:00:00Z'); w.say = { message: '', quiet: true }; await w.open(); await w.desk.start(); await w.desk.tick(); await w.quiet(id);
  assert.deepEqual([w.seen.length, (await w.desk.talk(id)).entries.at(-1).id, (await w.desk.read(id)).routines[0].last.quiet], [2, said.id, true]);
  await w.desk.save(id, { paused: true }); w.now = Date.parse('2026-12-28T04:00:00Z'); await w.desk.tick(); assert.equal(w.seen.length, 2, 'a disabled Bot sleeps');
});

test('a person only talking costs no reading; asked about a source it looks first', async t => {
  const w = await desk(t), { id } = await w.desk.make({ ...mine, sources: [{ kind: 'web', url: 'https://a.example/' }] });
  await w.tell(id, '谢谢'); assert.deepEqual([w.seen.length, w.seen[0].input.read], [1, undefined]);
  w.say = input => input.read ? { message: '有两条', ask: { question: '先看哪条？', options: [{ label: '第一条', hint: '推荐' }, { label: '第二条' }] } } : { message: '', look: true };
  const said = await w.tell(id, '有什么新的'); assert.deepEqual([said.text, said.steps.length, said.ask.options.length], ['有两条', 1, 2]);
  assert.deepEqual((await w.desk.list()).find(b => b.id === id).line, '先看哪条？');
  w.say = { message: '好' }; await w.tell(id, '第一条'); assert.equal((await w.desk.talk(id)).entries.find(e => e.ask).ask.done, '第一条');
});

test('memory: shared notes reach every Bot, a contradiction waits for the person, forgetting is for good', async t => {
  const w = await desk(t), { desk: d } = w, { id } = await d.make(mine), other = (await d.make({ ...mine, name: '二号' })).id;
  w.say = { message: '好', remember: [{ text: '叫我老师', everyone: true }, '标题不用感叹号', 1, ' '] };
  assert.deepEqual((await w.tell(id, '记住')).kept.map(n => [n.text, n.everyone]), [['叫我老师', true], ['标题不用感叹号', false]]);
  w.say = { message: '好' }; await w.tell(other, '在吗'); assert.deepEqual(w.seen.at(-1).notes, ['叫我老师']);
  w.say = { message: '好', remember: [{ text: '叫我名字', against: '叫我老师' }] };
  const clash = await w.tell(id, '以后叫名字'); assert.deepEqual([clash.kept, clash.clash.old.text], [undefined, '叫我老师']);
  await d.settle(id, clash.id, 'new'); await assert.rejects(d.settle(id, clash.id, 'old'), { status: 409 });
  assert.deepEqual((await d.read(other)).notes.map(n => n.text), ['叫我名字']);
  await d.forget(other, (await d.read(other)).notes[0].id); assert.deepEqual((await d.read(id)).notes.map(n => n.text), ['标题不用感叹号']);
});

test('one lost turn does not block the next, and plain words change nothing', async t => {
  const w = await desk(t), { id } = await w.desk.make(mine);
  w.say = null; assert.equal((await w.tell(id, 'x')).from, 'error');
  w.say = '随便说说'; assert.equal((await w.tell(id, 'x')).text, '随便说说');
  await w.desk.say(id, 'request-same', 'y'); await w.desk.say(id, 'request-same', 'y'); await w.quiet(id); assert.equal(w.seen.length, 3, 'the same request is one turn');
});

test('a turn asked for before a stop is answered after it', async t => {
  const w = await desk(t), { id } = await w.desk.make(mine);
  await w.desk.stop(); await w.desk.say(id, 'request-late', '在吗'); assert.equal(w.seen.length, 0);
  await w.open(); await w.desk.start(); assert.equal((await w.quiet(id)).entries.at(-1).text, '好');
});

test('a built-in Bot keeps its role and memory whatever runs it; its model is chosen for each turn', async t => {
  const w = await desk(t), { desk: d } = w;
  await d.remember('workflow-bot', 'request-1', '先发 X');
  const { message, remembered } = await d.turn('workflow-bot', 'request-2', '{}', d.choose(runtimes, 'native:claude-code', 'opus'), 'opus'); assert.deepEqual([message, remembered], ['好', []]);
  await d.turn('workflow-bot', 'request-2', '{}', d.choose(runtimes, 'native:claude-code', 'opus'), 'opus');
  await d.turn('workflow-bot', 'request-3', '{}', d.choose(runtimes, 'native:codex', ''));
  assert.deepEqual(w.seen.map(s => [s.program, s.model, s.role, s.notes]), [['/c', 'opus', 'plan', ['先发 X']], ['/x', undefined, 'plan', ['先发 X']]]);
});

test('bad input is refused, a missing Runtime is not replaced, and old history gives way', async t => {
  const w = await desk(t), { desk: d } = w;
  for (const bad of [{ name: ' ' }, { duty: '' }, { duty: '长'.repeat(30_000) }, { routines: [{}] }]) await assert.rejects(d.make({ ...mine, ...bad }), { status: 400 });
  assert.throws(() => d.choose(runtimes, 'native:pi', ''), /已不可用/); assert.throws(() => d.choose(runtimes, 'native:claude-code', 'gone'), /已不可用/);
  await assert.rejects(d.read('constructor'), { status: 404 }); await assert.rejects(d.remember('none', 'request-1', 'x'), { status: 404 });
  const { id } = await d.make(mine); await d.seen([runtimes[0]]); assert.match((await w.tell(id, 'x')).text, /没有可用的 codex/); assert.equal(w.seen.length, 0);
  assert.deepEqual(JSON.parse(fitInput({ a: 'y'.repeat(20000) }, ['旧'.repeat(3000), '新'.repeat(3000)])).history.map(h => h[0]), ['新']);
  assert.throws(() => fitInput({ a: 'y'.repeat(33000) }, []), /太长/); assert.equal(readAnswer('```json\n{"message":"a"}\n```').message, 'a');
});

test('a deleted Bot leaves nothing that wakes, a template can be made again, and what everyone knows stays', async t => {
  const w = await desk(t), { desk: d } = w, { id } = await d.make({ ...mine, routines: [daily] });
  await d.remember(id, 'request-a1', '只有它知道'); await d.remember(id, 'request-a2', '大家都知道', true);
  w.say = () => new Promise(go => { w.release = () => go({ message: '好' }); }); await d.say(id, 'request-a3', '你好');
  await assert.rejects(d.remove(id), { status: 409 }); while (!w.release) await new Promise(r => setTimeout(r, 5)); w.release(); await w.quiet(id);
  await new Promise(r => setTimeout(r, 20)); await d.remove(id); await d.remove(id);
  assert.equal((await d.list()).some(b => b.id === id), false); await assert.rejects(d.read(id), { status: 404 }); await assert.rejects(d.remove('chief'), { status: 400 });
  const seen = w.seen.length; w.now += 7 * 864e5; await d.tick(); assert.equal(w.seen.length, seen, 'its schedule is gone');
  const other = await d.make(mine); assert.deepEqual(other.notes.map(n => n.text), ['大家都知道']);
  w.say = { message: '好' }; await d.activate('bot-poteto', { choice: 'native:codex' }); await d.remove('bot-poteto'); assert.equal((await d.read('bot-poteto')).dormant, true);
  assert.equal((await d.activate('bot-poteto', { choice: 'native:codex' })).dormant, undefined);
});

test('a long duty is kept whole, talked with and proposed', async t => {
  const w = await desk(t), { desk: d } = w, duty = '先读完再动手。\n'.repeat(2500).trim(), { id } = await d.make({ ...mine, duty });
  assert.ok(Buffer.byteLength(duty) > 50_000); assert.equal((await d.read(id)).duty, duty);
  assert.equal((await w.tell(id, '你好')).text, '好'); assert.ok(w.seen.at(-1).role.includes(duty));
  w.say = { message: '可以', change: { name: '长', job: '长', duty } }; assert.equal((await w.tell('chief', '建一个')).card.draft.duty, duty);
  w.say = { message: '好', change: { name: '更长' } }; const again = (await w.tell('chief', '改名')).card; assert.deepEqual([again.draft.name, again.draft.duty], ['更长', duty]);
});
