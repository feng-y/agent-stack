import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { MessageDto, StateDto } from '../src/api/types.ts';
import { looksLikeStatus, managementRows, rows } from '../src/features/chat/provenance.ts';

const message = (id: string, kind: MessageDto['kind'], body: string, speaker = 'Chief'): MessageDto => ({
  id, kind, body, speaker, displayName: null, target: null, todoId: 'work', created: 1, state: null,
  runtimeState: null, replyId: null, threadId: null, source: null, relation: null, deliveryTodoIds: [],
});
const state = (messages: MessageDto[]) => ({ messages } as unknown as StateDto);

test('status dumps are recognized whole, truncated, or fenced after tool-talk', () => {
  assert.equal(looksLikeStatus('{"chief":{"native_session":"codex:x"}}'), true);
  assert.equal(looksLikeStatus('命令被截断。\n\n```text\n/root/.local/bin/chief-time\n{\n  "chief": {"native_session": "codex:x"},\n  "todos": []\n}\n```'), true);
  assert.equal(looksLikeStatus('Chief 已完成。\n\n```json\n{"answer": 42}\n```'), false);
  assert.equal(looksLikeStatus('普通结论'), false);
});

test('the main Chat keeps user/Chief conversation and moves probes and dumps to management records', () => {
  const messages = [
    message('input:u1', 'human_input', '请继续推进', 'Human'),
    message('input:probe', 'human_input', '<hc from="t1hg">只读核对</hc>', 'Human'),
    message('native:n1', 'native_reply', '已完成验收。'),
    message('native:n2', 'native_reply', '```text\n{"chief":{"binding":{"pid":1},"todos":[]}}\n```'),
    message('outbox:decision:d1', 'decision', '是否合入？'),
    message('outbox:answer:d1', 'management_record', '批准', 'Human decision'),
    message('action:a1', 'dispatch', 'Chief → Agent', 'Chief'),
  ];
  const chat = rows(state(messages));
  assert.deepEqual(chat.map(r => r.m.id), ['input:u1', 'native:n1', 'outbox:decision:d1', 'outbox:answer:d1']);
  const records = managementRows(state(messages)).map(m => m.id).sort();
  assert.deepEqual(records, ['action:a1', 'input:probe', 'native:n2']);
});

test('a wake conclusion stays in Chat unless a native reply to the same wake exists', () => {
  const wake = message('outbox:wake:w1', 'management_record', '已完成本轮核对。', 'Chief record');
  assert.deepEqual(rows(state([wake])).map(r => r.m.id), ['outbox:wake:w1']);
  const reply = { ...message('native:n1', 'native_reply', '已完成本轮核对。'), relation: 'chief-wake:w1' };
  assert.deepEqual(rows(state([wake, reply])).map(r => r.m.id), ['native:n1']);
  assert.deepEqual(managementRows(state([wake, reply])).map(m => m.id), ['outbox:wake:w1']);
});
