import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, writeFile, appendFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { HerdrClient } from '../dist/index.js';
import { parsePrompt, inputSteps, inputKey, nativeAnswers, answersMatch } from '../dist/interaction.js';

// Screen text captured live from Claude Code 2.1.341 and Codex 0.173.0.
const bar = '─'.repeat(60);
const dash = '╌'.repeat(60);
const questionFooter = '  ↑/↓ to navigate · enter to select · esc to cancel';
const claudeSingle = [
  '  Ask · Color', '', '  Pick a color?', '  ❯ 1. Red', '       warm', '    2. Blue', '       cool',
  '    3. Type something else', '', questionFooter].join('\n');
const claudeMulti = [
  '  Ask · Colors', '', '  Pick colors?', '  ❯ 1. [ ] Red', '           warm', '    2. [ ] Blue',
  '           cool', '    3. [ ] Green', '           fresh', '    4. [ ] Type something else', '       Submit',
  '', '  ↑/↓ to navigate · space to toggle · esc to cancel'].join('\n');
// Claude Code 2.1.329: left picker plus a fixed right stats column.
const legacyRule = '─'.repeat(40);
const legacyMain = [
  '  ' + legacyRule, '  ☐ Color', '', '  Choose the acceptance probe color', '  ❯ 1. Blue',
  '       A calm blue.', '    2. Green', '       A fresh green.', '    3. Type something.',
  '  ' + legacyRule, '    4. Chat about this', '',
  '  Enter to select · ↑/↓ to navigate · Esc to cancel', '', '', ''];
const legacySide = [
  'agent  steps  hit  read  write', 'turn   steps  hit  span', '  1      4     2    1     0',
  '  2      6     3    2     1', '', '', '', '', '', '', '', '', '', '', '', ''];
const claudeLegacy = legacyMain.map((x, i) => x.padEnd(60) + '│' + legacySide[i]).join('\n');
const claudeTabs = [
  '  Ask  Color   Size   Submit', '', '  Pick a size?', '  ❯ 1. S', '       small', '    2. M',
  '       medium', '    3. L', '       large', '    4. Type something else', '',
  '  ↑/↓ to navigate · ←/→ to switch · enter to select · esc to cancel'].join('\n');
const claudeReview = [
  '  Ask  Color ✔   Size ✔   Submit', '', '  Color:  Red', '  Size:   M', '', '  ❯ 1. Submit answers',
  '    2. Cancel', '', '  ↑/↓ to navigate · ←/→ to switch · enter to select · esc to cancel'].join('\n');
const mixedFirst = [
  '  Ask  Colors   Size   Submit', '', '  Pick colors?', '  ❯ 1. [ ] Red', '       red',
  '    2. [ ] Blue', '       blue', '    3. [ ] Type something else', '       Next', '',
  '  ↑/↓ to navigate · ←/→ to switch · space to toggle · esc to cancel'].join('\n');
const mixedSecond = [
  '  Ask  Colors ✔   Size   Submit', '', '  Pick a size?', '  ❯ 1. S (small)', '       small',
  '    2. M (medium)', '       medium', '    3. Type something else', '',
  '  ↑/↓ to navigate · ←/→ to switch · enter to select · esc to cancel'].join('\n');
const codex = [
  '  Question 1/1 (1 unanswered)', '  Pick a color?', '', '  › 1. Red                warm',
  '    2. Blue               cool', '    3. None of the above  Optionally, add details in notes (tab)',
  '', '  tab to add notes | enter to submit answer | esc to interrupt'].join('\n');
const claudeFetch = [
  ' Fetch               ctrl+x r to report unwanted prompt',
  ' Claude wants to fetch content from example.com', '',
  dash, ' url: https://example.com/', ' prompt: What is the page title?', dash, '',
  ' Do you want to allow Claude to fetch this content?',
  ' ❯ 1. Yes', "   2. Yes, and don't ask again for example.com",
  '   3. No, and tell Claude what to do differently', '',
  ' enter to confirm · esc to cancel'].join('\n');
const claudeSearch = [
  ' Tool use', ' │ Claude wants to search the web for: example domain', dash,
  ' Web Search("example domain")', dash, '',
  ' Do you want to proceed?', ' ❯ 1. Yes',
  "   2. Yes, and don't ask again for Web Search commands in /tmp/parity",
  '   3. No', '', ' tab to amend · esc to cancel'].join('\n');
const codexApproval = [
  '  Would you like to run the following command?', '', '  Environment: local', '',
  '  Reason: May I run the exact command outside the sandbox?', '',
  '  $ echo hi > /tmp/parity/outside.txt', '', '',
  '› 1. Yes, proceed (y)',
  "  2. Yes, and don't ask again for commands that start with `echo hi` (p)",
  '  3. No, and tell Codex what to do differently (esc)', '',
  '  Press enter to confirm or esc to cancel'].join('\n');

function permission(title, target, body, ask) {
  return ['old output', bar, ' ' + title, ' ' + target, '', dash, body, dash, '', ' ' + ask, ' ❯ 1. Yes',
    '   2. Yes, and switch to accept edits for this session', '   3. No', '',
    ' tab to amend · ctrl+x r to report unwanted prompt · esc to cancel'].join('\n');
}
const bash = permission('Bash command', 'Write a test file under /tmp', ' printf x > /tmp/parity/perm.txt', 'Do you want to proceed?');
const write = permission('Create file', '../parity/write-check.txt', '  1 hi', 'Do you want to create write-check.txt?');
const edit = permission('Edit file', '../parity/write-check.txt', ' 1 -hi\n 1 +bye', 'Do you want to make this edit to write-check.txt?');

const call = (tool, call_id, input) => ({kind: 'tool_call', tool, call_id, truncated: false, text: JSON.stringify(input)});
const rawCall = (tool, call_id, text) => ({kind: 'tool_call', tool, call_id, truncated: false, text});
const claudeQuestion = (id = 'call_q', questions = [{question: 'Pick a color?', header: 'Color',
  options: [{label: 'Red', description: 'warm'}, {label: 'Blue', description: 'cool'}], multiSelect: false}]) =>
  call('AskUserQuestion', id, {questions});
const twoQuestions = [claudeQuestion('call_two', [
  {question: 'Pick a color?', header: 'Color', options: [{label: 'Red', description: 'red'}, {label: 'Blue', description: 'blue'}], multiSelect: false},
  {question: 'Pick a size?', header: 'Size', options: [{label: 'S', description: 'small'}, {label: 'M', description: 'medium'}, {label: 'L', description: 'large'}], multiSelect: false}])];
const mixedQuestions = [claudeQuestion('call_mixed', [
  {question: 'Pick colors?', header: 'Colors', options: [{label: 'Red', description: 'red'}, {label: 'Blue', description: 'blue'}], multiSelect: true},
  {question: 'Pick a size?', header: 'Size', options: [{label: 'S (small)', description: 'small'}, {label: 'M (medium)', description: 'medium'}], multiSelect: false}])];
const codexQuestion = call('request_user_input', 'call_x', {questions: [{id: 'color', header: 'Color',
  question: 'Pick a color?', options: [{label: 'Red', description: 'warm'}, {label: 'Blue', description: 'cool'}]}]});
const isCode = code => e => e.code === code;

test('verified Claude fetch/search and Codex command approvals bind the native call', () => {
  const fetch = parsePrompt('claude-code', claudeFetch,
    [call('WebFetch', 'call_f', {url: 'https://example.com/', prompt: 'What is the page title?'})], 'permission');
  assert.equal(fetch.prompt.kind, 'approval');
  assert.equal(fetch.prompt.tool, 'WebFetch');
  assert.equal(fetch.prompt.native_call_id, 'call_f');
  assert.deepEqual(inputSteps(fetch.prompt, {kind: 'approval', decision: 'allow_once'}).map(s => s.keys), [['1']]);

  const search = parsePrompt('claude-code', claudeSearch,
    [call('WebSearch', 'call_s', {query: 'example domain'})], 'permission');
  assert.equal(search.prompt.tool, 'WebSearch');
  assert.equal(search.prompt.native_call_id, 'call_s');

  const codexCmd = parsePrompt('codex', codexApproval,
    [rawCall('exec', 'call_c', 'text(await tools.exec_command({cmd:"echo hi > /tmp/parity/outside.txt"}))')], 'permission');
  assert.equal(codexCmd.prompt.kind, 'approval');
  assert.equal(codexCmd.prompt.tool, 'exec');
  assert.equal(codexCmd.prompt.native_call_id, 'call_c');
  assert.equal(codexCmd.prompt.command, 'echo hi > /tmp/parity/outside.txt');
  assert.deepEqual(inputSteps(codexCmd.prompt, {kind: 'approval', decision: 'deny'}).map(s => s.keys), [['esc']]);

  // A changed target or an unknown option shape stays unsupported.
  assert.equal(parsePrompt('claude-code', claudeFetch, [], 'permission').prompt.native_call_id, null);
  assert.equal(parsePrompt('codex', codexApproval.replace('Yes, proceed', 'Maybe'), [], 'permission'), null);
});

test('real permission boxes allow one-time allow or deny, never a persistent grant', () => {
  for (const [screen, tool] of [[bash, 'Bash'], [write, 'Write'], [edit, 'Edit']]) {
    const p = parsePrompt('claude-code', screen, [call(tool, 'call_p', tool === 'Bash'
      ? {command: 'printf x > /tmp/parity/perm.txt'} : {file_path: '/tmp/parity/write-check.txt'})], 'permission');
    assert.equal(p.prompt.kind, 'approval');
    assert.equal(p.prompt.tool, tool);
    assert.equal(p.prompt.native_call_id, 'call_p');
    assert.deepEqual(inputSteps(p.prompt, {kind: 'approval', decision: 'allow_once'}).map(s => s.keys), [['1']]);
    assert.deepEqual(inputSteps(p.prompt, {kind: 'approval', decision: 'deny'}).map(s => s.keys), [['esc']]);
    assert.throws(() => inputKey(p.prompt, {kind: 'approval', decision: 'always'}), isCode('invalid'));
  }
  assert.equal(parsePrompt('claude-code', bash, [], 'question'), null);
  assert.equal(parsePrompt('claude-code', bash.replace('Do you want to proceed?', 'Delete everything?'), [], 'permission'), null);
  // A clipped box (no top rule) must not be read from its tail.
  assert.equal(parsePrompt('claude-code', bash.split('\n').slice(3).join('\n'), [], 'permission'), null);
});

test('Claude 2.1.329 Bash approval binds the exact command in its projected permission pane', () => {
  const command = 'printf x > /tmp/parity/perm.txt';
  const left = ['old output', bar, ' Bash command',
    ' Tip: auto mode handles these prompts for you — choose "switch to auto mode" below',
    ' Write approval marker file', dash, ' ' + command, dash,
    ' Do you want to proceed?', ' ❯ 1. Yes',
    '   2. Yes, and always allow access to /tmp/parity from this project',
    '   3. Yes, and switch to auto mode · auto mode handles these prompts for you',
    '   4. No', '', ' Esc to cancel · Tab to amend', '', ''];
  const screen = left.map((x, i) => x.padEnd(100) + '│' + (legacySide[i] ?? '')).join('\n');
  const pending = call('Bash', 'legacy_bash', {command});
  const p = parsePrompt('claude-code', screen, [pending], 'permission');
  assert.equal(p.prompt.native_call_id, 'legacy_bash');
  assert.equal(p.prompt.command, command);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'approval', decision: 'allow_once'}).map(s => s.keys), [['1']]);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'approval', decision: 'deny'}).map(s => s.keys), [['esc']]);
  assert.equal(parsePrompt('claude-code', screen, [], 'permission'), null);
  assert.equal(parsePrompt('claude-code', screen, [call('Bash', 'different', {command: command + 'x'})], 'permission'), null);
  assert.equal(parsePrompt('claude-code', screen, [pending, call('Bash', 'duplicate', {command})], 'permission'), null);
  assert.equal(parsePrompt('claude-code', screen.replace('agent  steps  hit', 'agent  counts hit'), [pending], 'permission'), null);
  assert.equal(parsePrompt('claude-code', screen.replace('❯ 1. Yes', '❯ 1. Yes, and tell Claude what to do'), [pending], 'permission'), null);
});

test('Claude pickers are bound to the outstanding native question and its options', () => {
  const p = parsePrompt('claude-code', claudeSingle, [claudeQuestion()], 'question');
  assert.equal(p.prompt.kind, 'question');
  assert.equal(p.prompt.native_call_id, 'call_q');
  assert.equal(p.prompt.current, 0);
  assert.deepEqual(p.prompt.questions[0].options.map(o => o.label), ['Red', 'Blue']);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'q0', picks: [1]}]})
    .map(s => s.keys), [['2']]);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'q0', picks: [], other: 'teal'}]})
    .map(s => s.kind === 'text' ? s.text : s.keys.join(' ')), ['3', 'teal', 'enter']);
  assert.throws(() => inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'q0', picks: [2]}]}), isCode('invalid'));
  assert.throws(() => inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'q0', picks: [0, 1]}]}), isCode('unsupported'));
  // A screen without the log still proves exactly one question; multi-question needs the log.
  assert.equal(parsePrompt('claude-code', claudeSingle, [], 'question').prompt.native_call_id, null);
  assert.equal(parsePrompt('claude-code', claudeTabs, [], 'question'), null);
  assert.equal(parsePrompt('claude-code', claudeSingle.replace('Red', 'Green'), [claudeQuestion()], 'question'), null);
  assert.equal(parsePrompt('claude-code', claudeSingle, [claudeQuestion(), {...claudeQuestion(), call_id: 'other'}], 'question'), null);
  assert.equal(parsePrompt('claude-code', claudeSingle, [claudeQuestion(), {kind: 'tool_result', call_id: 'call_q'}], 'question'), null);
});

test('Claude 2.1.329 single-select projects the fixed sidebar and ignores Chat', () => {
  const oldQuestion = (multiSelect = false) => call('AskUserQuestion', 'call_old', {questions: [{
    question: 'Choose the acceptance probe color', header: 'Color',
    options: [{label: 'Blue', description: 'A calm blue.'}, {label: 'Green', description: 'A fresh green.'}],
    multiSelect}]});
  const p = parsePrompt('claude-code', claudeLegacy, [oldQuestion()], 'question');
  assert.equal(p.prompt.native_call_id, 'call_old');
  assert.equal(p.prompt.questions[0].header, 'Color');
  assert.equal(p.prompt.questions[0].text, 'Choose the acceptance probe color');
  assert.deepEqual(p.prompt.questions[0].options.map(o => o.label), ['Blue', 'Green']);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'q0', picks: [1]}]})
    .map(s => s.keys), [['2']]);
  assert.equal(p.prompt.supports_other, false);
  assert.throws(() => inputSteps(p.prompt, {kind: 'question',
    answers: [{question_id: 'q0', picks: [], other: 'teal'}]}), isCode('unsupported'));
  // One question is still screen-only without the log.
  assert.equal(parsePrompt('claude-code', claudeLegacy, [], 'question').prompt.native_call_id, null);
  // The `│` projection needs both stats headers; a pipe alone is not proof.
  assert.equal(parsePrompt('claude-code', claudeLegacy.replace('agent  steps  hit', 'agent  counts hit'),
    [oldQuestion()], 'question'), null);
  // Chat about this is never an option, even when focused.
  assert.equal(parsePrompt('claude-code', claudeLegacy.replace('    4. Chat about this', '  ❯ 4. Chat about this'),
    [oldQuestion()], 'question'), null);
  // Nor is it the Other row when the separator is missing.
  const noRule = legacyMain.filter((_, i) => i !== 9)
    .map((x, i) => x.padEnd(60) + '│' + legacySide[i]).join('\n');
  assert.equal(parsePrompt('claude-code', noRule, [oldQuestion()], 'question'), null);
  // This layout proves single-select only.
  assert.equal(parsePrompt('claude-code', claudeLegacy, [oldQuestion(true)], 'question'), null);
});

test('Claude multi-select and multi-question produce gated step sequences', () => {
  const multi = parsePrompt('claude-code', claudeMulti, [], 'question');
  assert.deepEqual(multi.prompt.questions[0].options.map(o => o.label), ['Red', 'Blue', 'Green']);
  assert.deepEqual(inputSteps(multi.prompt, {kind: 'question', answers: [{question_id: 'q0', picks: [0, 2]}]})
    .map(s => s.keys), [['1', '3'], ['tab'], ['enter']]);
  // Live: digits toggle picks and the Other row, typing opens its editor,
  // Enter confirms the text, the next Enter submits.
  assert.deepEqual(inputSteps(multi.prompt, {kind: 'question',
    answers: [{question_id: 'q0', picks: [0], other: 'teal'}]})
    .map(s => s.kind === 'text' ? s.text : s.keys), [['1', '4'], 'teal', ['enter'], ['enter']]);

  const first = parsePrompt('claude-code', [bar, '  Ask  Color   Size   Submit', '', '  Pick a color?',
    '  ❯ 1. Red', '       red', '    2. Blue', '       blue', '    3. Type something else', '',
    '  ↑/↓ to navigate · ←/→ to switch · enter to select · esc to cancel'].join('\n'), twoQuestions, 'question');
  assert.equal(first.prompt.current, 0);
  assert.deepEqual(inputSteps(first.prompt, {kind: 'question',
    answers: [{question_id: 'q0', picks: [0]}, {question_id: 'q1', picks: [1]}]})
    .map(s => ({keys: s.keys, expect: s.expect})), [
    {keys: ['1'], expect: {stage: 'question', current: 0}},
    {keys: ['2'], expect: {stage: 'question', current: 1}},
    {keys: ['1'], expect: {stage: 'review'}}]);
  assert.equal(parsePrompt('claude-code', claudeTabs, twoQuestions, 'question').prompt.current, 1);
  const review = parsePrompt('claude-code', claudeReview, twoQuestions, 'question');
  assert.equal(review.prompt.stage, 'review');
  assert.equal(review.prompt.native_call_id, 'call_two');

  // Mixed multi-question: a multi-select question advances with Tab (no pick
  // is committed); Other advances after its editor is confirmed.
  const mixed = parsePrompt('claude-code', mixedFirst, mixedQuestions, 'question');
  assert.equal(mixed.prompt.current, 0);
  assert.deepEqual(inputSteps(mixed.prompt, {kind: 'question',
    answers: [{question_id: 'q0', picks: [0]}, {question_id: 'q1', picks: [1]}]})
    .map(s => s.keys), [['1'], ['tab'], ['2'], ['1']]);
  assert.deepEqual(inputSteps(mixed.prompt, {kind: 'question',
    answers: [{question_id: 'q0', picks: [0], other: 'teal'}, {question_id: 'q1', picks: [1]}]})
    .map(s => s.kind === 'text' ? s.text : s.keys), [['1', '3'], 'teal', ['enter'], ['enter'], ['2'], ['1']]);
  assert.equal(parsePrompt('claude-code', mixedSecond, mixedQuestions, 'question').prompt.current, 1);
});

test('Codex picker requires the exact outstanding request; multi and notes steps are exact', () => {
  const p = parsePrompt('codex', codex, [codexQuestion], 'question');
  assert.equal(p.prompt.native_call_id, 'call_x');
  assert.equal(p.prompt.current, 0);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'color', picks: [1]}]})
    .map(s => s.keys), [['2']]);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'color', picks: [], other: 'teal'}]})
    .map(s => s.kind === 'text' ? s.text : s.keys), [['down', 'down'], ['tab'], 'teal', ['enter']]);
  // Live: notes attach to the highlighted pick; no key is needed for row 0.
  assert.deepEqual(inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'color', picks: [1], other: 'teal'}]})
    .map(s => s.kind === 'text' ? s.text : s.keys), [['down'], ['tab'], 'teal', ['enter']]);
  assert.deepEqual(inputSteps(p.prompt, {kind: 'question', answers: [{question_id: 'color', picks: [0], other: 'mint'}]})
    .map(s => s.kind === 'text' ? s.text : s.keys), [['tab'], 'mint', ['enter']]);
  assert.equal(parsePrompt('codex', codex, [], 'question'), null);
  assert.equal(parsePrompt('codex', codex.replace('warm', 'changed'), [codexQuestion], 'question'), null);
  assert.equal(parsePrompt('codex', codex, [codexQuestion, {kind: 'tool_result', call_id: 'call_x'}], 'question'), null);
  assert.equal(parsePrompt('codex', codex, [codexQuestion, {...codexQuestion, call_id: 'other'}], 'question'), null);
});

test('native answer maps keep the exact runtime labels', () => {
  const claude = parsePrompt('claude-code', claudeMulti, [], 'question').prompt;
  const claudeText = 'The user answered: "Pick colors?"="Red, teal". Read the answers carefully.';
  const claudeNative = nativeAnswers(claude, claudeText);
  assert.deepEqual(claudeNative, {q0: ['Red, teal']});
  assert.equal(answersMatch(claude, [{question_id: 'q0', picks: [0], other: 'teal'}], claudeNative), true);
  assert.equal(answersMatch(claude, [{question_id: 'q0', picks: [1]}], claudeNative), false);
  assert.equal(nativeAnswers(claude, 'no answer map here'), null);

  const codexPrompt = parsePrompt('codex', codex, [codexQuestion], 'question').prompt;
  const codexNative = nativeAnswers(codexPrompt, '{"answers":{"color":{"answers":["Blue","user_note: teal"]}}}');
  assert.deepEqual(codexNative, {color: ['Blue', 'user_note: teal']});
  assert.equal(answersMatch(codexPrompt, [{question_id: 'color', picks: [1], other: 'teal'}], codexNative), true);
  assert.equal(answersMatch(codexPrompt, [{question_id: 'color', picks: [0]}], codexNative), false);
});

async function fixture(t, screen = bash, app = 'claude-code', codexApproval = false, question = null) {
  const dir = await mkdtemp(join(tmpdir(), 'herdr-interaction-'));
  t.after(() => rm(dir, {recursive: true, force: true}));
  const path = join(dir, 'native.jsonl'), entry = {type: 'assistant', uuid: 'u1',
    message: {role: 'assistant', content: [{type: 'tool_use', id: 'call_p', name: 'Bash',
      input: {command: 'printf x > /tmp/parity/perm.txt'}}]}};
  if (question) entry.message.content = [{type:'tool_use', id:question.call_id,
    name:question.tool, input:JSON.parse(question.text)}];
  const isCodex = app === 'codex', callId = question?.call_id ?? (isCodex && !codexApproval ? 'call_x' : 'call_p');
  const record = isCodex ? {type: 'response_item', payload: codexApproval
    ? {type: 'custom_tool_call', name: 'exec', call_id: callId,
      input: 'text(await tools.exec_command({cmd:"echo hi > /tmp/parity/outside.txt"}))'}
    : {type: 'function_call', name: 'request_user_input', call_id: callId,
      arguments: codexQuestion.text}} : entry;
  await writeFile(path, JSON.stringify(record) + '\n');
  let shown = screen, state = 'blocked', statusMs = 2, sends = 0, lose = false, loseAfter = false, changeOnRead = 0, failOnRead = 0, reads = 0;
  let reply = null, replyRows = null, replyError = undefined, onKeys = null;
  let kind = question ? 'question' : codexApproval ? 'permission' : isCodex ? 'question' : 'permission', msg = '';
  const hc = async args => {
    if (args[0] === 'server') return {core: {id: 'core'}};
    if (args[0] === 'get') return {state: 'live', reported: true, created_ms: 1, pid: 11, foreground: {pid: 12},
      turn: 1, status_ms: statusMs, status: {app, state, kind, msg}};
    if (args[0] === 'read') {
      assert.deepEqual(args, ['read', '--json', '--lines', '0', 't1']);
      reads++;
      if (failOnRead === reads) throw Error('inspection connection unavailable');
      if (changeOnRead === reads) shown = permission('Bash command', 'Write a test file under /tmp', ' printf other', 'Do you want to proceed?');
      return {complete: true, text: shown};
    }
    if (args[0] === 'keys') {
      sends++; assert.deepEqual(args.slice(0, 3), ['keys', '--json', 't1']);
      if (lose) throw Error('lost reply');
      if (onKeys) await onKeys(args.slice(3), sends);
      if (replyRows !== null) for (const row of replyRows) await appendFile(path, JSON.stringify(row) + '\n');
      else if (reply !== null) await appendFile(path, JSON.stringify(isCodex
        ? {type: 'response_item', payload: {type: 'function_call_output', call_id: callId, output: reply}}
        : {type: 'user', uuid: 'r' + sends, timestamp: new Date().toISOString(),
          message: {role: 'user', content: [{type: 'tool_result', tool_use_id: callId, content: reply, is_error: replyError}]}}) + '\n');
      if (loseAfter) throw Error('lost reply after native dispatch');
      return {ok: true};
    }
    throw Error('unexpected HC operation ' + args[0]);
  };
  const create = () => new HerdrClient({hc, resolve: async () => ({format: isCodex ? 'codex' : 'claude', session: 's', path, source: 'open_file'}),
    claimsDir: join(dir, 'claims')});
  return {create, path, setScreen: x => { shown = x; }, setStatus: x => { state = x; },
    setKind: (k, m = '') => { kind = k; msg = m; }, lose: () => { lose = true; },
    loseAfter: () => { loseAfter = true; },
    reply: (x, isError) => { reply = x; replyError = isError; },
    replyRows: rows => { replyRows = rows; },
    onKeys: fn => { onKeys = fn; },
    failReadAt: n => { failOnRead = reads + n; },
    changeAt: n => { changeOnRead = reads + n; }, sends: () => sends};
}

test('card is read-only and a stale request never sends', async t => {
  const f = await fixture(t), c = f.create();
  const card = await c.card('t1');
  assert.equal(card.state, 'ready');
  assert.equal(card.prompt.native_call_id, 'call_p');
  assert.equal(f.sends(), 0);
  f.setScreen(permission('Bash command', 'Write a test file under /tmp', ' printf changed', 'Do you want to proceed?'));
  await assert.rejects(c.approve('t1', card.binding, card.request_id, 'allow_once'), isCode('changed'));
  assert.equal(f.sends(), 0);
});

test('same request claimed by two client instances dispatches only once', async t => {
  const f = await fixture(t), a = f.create(), b = f.create(), card = await a.card('t1');
  const out = await Promise.all([a.approve('t1', card.binding, card.request_id, 'allow_once'),
    b.approve('t1', card.binding, card.request_id, 'deny')]);
  assert.equal(f.sends(), 1);
  assert.deepEqual(out.map(x => x.submission).sort(), ['already_claimed', 'hc_returned']);
  assert.ok(out.every(x => x.native_delivery === 'unconfirmed'));
});

test('request changes after claim, before the key: zero dispatch', async t => {
  const f = await fixture(t), c = f.create(), card = await c.card('t1');
  f.changeAt(1);
  await assert.rejects(c.approve('t1', card.binding, card.request_id, 'deny'), isCode('changed'));
  assert.equal(f.sends(), 0);
  // Re-inspect after the original request returns. No key was attempted, so
  // the earlier claim must not prevent this newly verified action.
  f.setScreen(bash);
  const fresh = f.create(), current = await fresh.card('t1');
  assert.equal(current.request_id, card.request_id);
  f.reply('(Bash completed with no output)', false);
  const receipt = await fresh.approve('t1', current.binding, current.request_id, 'allow_once');
  assert.equal(receipt.native_result, 'confirmed');
  assert.equal(f.sends(), 1);
});

test('lost key receipt retains the claim and exposes partial state', async t => {
  const f = await fixture(t), a = f.create(), card = await a.card('t1');
  f.lose();
  const receipt = await a.approve('t1', card.binding, card.request_id, 'allow_once');
  assert.equal(receipt.submission, 'unconfirmed');
  assert.equal(receipt.stopped, 'unconfirmed');
  assert.equal(receipt.native_result, 'pending');
  assert.equal((await f.create().approve('t1', card.binding, card.request_id, 'allow_once')).submission, 'already_claimed');
  f.setScreen(permission('Bash command', 'Write a test file under /tmp', ' printf first', 'Do you want to proceed?'));
  const next = await a.card('t1');
  assert.notEqual(next.request_id, card.request_id);
  assert.equal((await a.approve('t1', next.binding, next.request_id, 'allow_once')).submission, 'already_claimed');
  assert.equal(f.sends(), 1);
});

test('only an explicit native rejection is declined; failures and aborts stay unknown', async t => {
  const rejection = "The user doesn't want to proceed with this tool use. The tool use was rejected (eg. if it was a file edit, the new_string was NOT written to the file).";
  for (const [text, isError, result, outcome] of [
    ['Exit code 1\nboom', true, 'confirmed', 'ran'],
    ['(Bash completed with no output)', false, 'confirmed', 'ran'],
    [rejection, true, 'declined', 'rejected'],
    ['<tool_use_error>blocked</tool_use_error>', true, 'unknown', 'unknown'],
    ['PreToolUse:Bash hook error: blocked', true, 'unknown', 'unknown'],
    [rejection, undefined, 'unknown', 'unknown'],
  ]) {
    const f = await fixture(t), c = f.create(), card = await c.card('t1');
    f.reply(text, isError);
    const receipt = await c.approve('t1', card.binding, card.request_id, 'allow_once');
    assert.equal(receipt.native_result, result);
    assert.equal(receipt.native_outcome, outcome);
    assert.equal(receipt.native_answer, null);
    assert.equal(receipt.native_answer_match, null);
  }
});

test('Codex approval outcomes use the bound call, not aborted text alone', async t => {
  const f = await fixture(t, codexApproval, 'codex', true), c = f.create(), card = await c.card('t1');
  assert.equal(card.state, 'ready');
  assert.equal(card.prompt.native_call_id, 'call_p');
  f.reply('Script completed\nWall time 6.3 seconds\nOutput:\n\n' +
    '{"chunk_id":"x","exit_code":1,"output":"fail"}');
  const ran = await c.approve('t1', card.binding, card.request_id, 'allow_once');
  assert.equal(ran.native_result, 'confirmed');
  assert.equal(ran.native_outcome, 'ran');

  const g = await fixture(t, codexApproval, 'codex', true), d = g.create(), next = await d.card('t1');
  g.reply('aborted by user after 4.1s');
  const aborted = await d.approve('t1', next.binding, next.request_id, 'deny');
  assert.equal(aborted.native_result, 'unknown');
  assert.equal(aborted.native_outcome, 'aborted');
});

test('Codex approval longer than the exec yield confirms through the cell wait', async t => {
  const f = await fixture(t, codexApproval, 'codex', true), c = f.create(), card = await c.card('t1');
  f.replyRows([
    {type: 'response_item', payload: {type: 'custom_tool_call_output', call_id: 'call_p',
      output: 'Script running with cell ID 1\nWall time 31.0 seconds\nOutput:\n'}},
    {type: 'response_item', payload: {type: 'function_call', name: 'wait', call_id: 'call_w',
      arguments: '{"cell_id":"1","yield_time_ms":10000}'}},
    {type: 'response_item', payload: {type: 'function_call_output', call_id: 'call_w', output: [
      {type: 'input_text', text: 'Script completed\nWall time 0.0 seconds\nOutput:\n'},
      {type: 'input_text', text: '{"chunk_id":"x","exit_code":0,"output":""}'}]}},
  ]);
  const receipt = await c.approve('t1', card.binding, card.request_id, 'allow_once');
  assert.equal(receipt.native_result, 'confirmed');
  assert.equal(receipt.native_outcome, 'ran');
});
test('unsupported and unblocked prompts are explicit, not guessed or sent', async t => {
  const f = await fixture(t, 'Do you want to proceed?\n1. Yes'), c = f.create();
  assert.equal((await c.card('t1')).state, 'unsupported');
  f.setStatus('working');
  assert.equal((await c.card('t1')).state, 'none');
  assert.equal(f.sends(), 0);
});

test('structured blocker reports HC evidence without making unrelated requests actionable', async t => {
  for (const app of ['claude-code', 'codex']) {
    const f = await fixture(t, app === 'codex' ? codex : bash, app), c = f.create();
    const original = await c.card('t1');
    assert.equal(original.state, 'ready');
    assert.equal(original.blocker.kind, app === 'codex' ? 'question' : 'permission');
    for (const [kind, msg, want] of [
      ['auth', 'sign in', 'authentication'],
      ['permission', 'trust this folder', 'workspace_trust'],
      [undefined, 'unclassified', 'unknown']
    ]) {
      f.setKind(kind, msg);
      const card = await c.card('t1');
      assert.equal(card.state, 'unsupported');
      assert.deepEqual(card.blocker, {kind: want, native_kind: kind ?? null, message: msg,
        source: 'hc_status', turn: 1, status_ms: 2});
      assert.equal('binding' in card, false);
      const action = app === 'codex'
        ? c.answer('t1', original.binding, original.request_id, [{question_id: 'color', picks: [0]}])
        : c.approve('t1', original.binding, original.request_id, 'allow_once');
      await assert.rejects(action, isCode('changed'));
    }
    f.setStatus('error');
    const card = await c.card('t1');
    assert.equal(card.blocker.kind, 'runtime_error');
    assert.equal(card.state, 'unsupported');
    assert.equal(f.sends(), 0);
  }
});

test('Codex structured Card to Answer correlates its native result', async t => {
  const f = await fixture(t, codex, 'codex'), c = f.create();
  const card = await c.card('t1');
  assert.equal(card.state, 'ready');
  assert.equal(card.blocker.kind, 'question');
  assert.equal(card.prompt.native_call_id, 'call_x');
  f.reply(JSON.stringify({answers:{color:{answers:['Blue']}}}));
  const receipt = await c.answer('t1', card.binding, card.request_id, [{question_id:'color',picks:[1]}]);
  assert.equal(receipt.native_result, 'confirmed');
  assert.equal(receipt.native_answer_match, true);
  assert.equal(f.sends(), 1);
});

test('lost transport receipt after native Answer is correlated without redispatch', async t => {
  const f = await fixture(t, codex, 'codex'), c = f.create();
  const card = await c.card('t1');
  assert.equal(card.state, 'ready');
  f.reply(JSON.stringify({answers:{color:{answers:['Blue']}}}));
  f.loseAfter();
  const answers = [{question_id:'color',picks:[1]}];
  const receipt = await c.answer('t1', card.binding, card.request_id, answers);
  assert.equal(receipt.submission, 'unconfirmed');
  assert.equal(receipt.native_result, 'confirmed');
  assert.equal(receipt.native_answer_match, true);
  const reconnect = f.create();
  f.setStatus('working');
  assert.equal((await reconnect.card('t1')).state, 'none');
  assert.deepEqual(await reconnect.interactionReceipt('t1', card.binding, card.request_id), {
    binding:card.binding, request_id:card.request_id, action:'question', submission:'unconfirmed',
    native_result:'confirmed', native_outcome:'ran', native_answer_match:true,
  });
  assert.equal(await reconnect.interactionReceipt('t1', '0'.repeat(64), card.request_id), null);
  assert.equal(await reconnect.interactionReceipt('t1', card.binding, '0'.repeat(64)), null);
  assert.equal(await reconnect.interactionReceipt('t2', card.binding, card.request_id), null);
  await assert.rejects(reconnect.interactionReceipt('t1','short',card.request_id),isCode('invalid'));
  // The native result closes the request; reconnect cannot replay it.
  await assert.rejects(reconnect.answer('t1', card.binding, card.request_id, answers), isCode('changed'));
  assert.equal(f.sends(), 1);
});


test('lost approval receipt after native completion retains the executed result', async t => {
  const f = await fixture(t), c = f.create(), card = await c.card('t1');
  f.reply('(Bash completed with no output)', false);
  f.loseAfter();
  const receipt = await c.approve('t1', card.binding, card.request_id, 'allow_once');
  assert.equal(receipt.submission, 'unconfirmed');
  assert.equal(receipt.stopped, 'unconfirmed');
  assert.equal(receipt.native_result, 'confirmed');
  assert.equal(receipt.native_outcome, 'ran');
  const fresh = f.create();
  f.setStatus('working');
  assert.deepEqual(await fresh.interactionReceipt('t1', card.binding, card.request_id), {
    binding:card.binding, request_id:card.request_id, action:'approval', submission:'unconfirmed',
    native_result:'confirmed', native_outcome:'ran', native_answer_match:null,
  });
  await assert.rejects(fresh.approve('t1', card.binding, card.request_id, 'allow_once'), isCode('changed'));
  assert.equal(f.sends(), 1);
});

test('multi-question receipt loss retains partial progress and forbids replay', async t => {
  const first = [bar, '  Ask  Color   Size   Submit', '', '  Pick a color?',
    '  ❯ 1. Red', '       red', '    2. Blue', '       blue', '    3. Type something else', '',
    '  ↑/↓ to navigate · ←/→ to switch · enter to select · esc to cancel'].join('\n');
  const f = await fixture(t, first, 'claude-code', false, twoQuestions[0]);
  const c = f.create(), card = await c.card('t1');
  assert.equal(card.state, 'ready');
  const actions = [];
  f.onKeys((keys, count) => {
    actions.push(keys);
    if (count === 1) f.setScreen(claudeTabs);
    else if (count === 2) throw Error('second step receipt lost');
    else assert.fail('unexpected third step');
  });
  const answers = [{question_id:'q0',picks:[0]}, {question_id:'q1',picks:[1]}];
  const receipt = await c.answer('t1', card.binding, card.request_id, answers);
  assert.equal(receipt.submission, 'unconfirmed');
  assert.equal(receipt.stopped, 'unconfirmed');
  assert.equal(receipt.steps_sent, 1);
  assert.equal(receipt.steps_total, 3);
  assert.equal(receipt.native_result, 'pending');
  assert.deepEqual(actions, [['1'], ['2']]);
  const fresh = f.create(), remaining = await fresh.card('t1');
  assert.equal(remaining.request_id, card.request_id);
  assert.equal(remaining.prompt.current, 1);
  assert.equal((await fresh.interactionReceipt('t1', card.binding, card.request_id)).native_result, 'pending');
  const duplicate = await fresh.answer('t1', remaining.binding, remaining.request_id, answers);
  assert.equal(duplicate.submission, 'already_claimed');
  assert.equal((await fresh.interactionReceipt('t1', card.binding, card.request_id)).native_result, 'pending');
  assert.equal(f.sends(), 2);
});


test('inspection connection loss before dispatch permits a newly verified request', async t => {
  const f = await fixture(t), c = f.create(), card = await c.card('t1');
  // First read checks the current request; second read occurs after claiming
  // but before any key can leave the client.
  f.failReadAt(2);
  await assert.rejects(c.approve('t1', card.binding, card.request_id, 'allow_once'),
    /inspection connection unavailable/);
  assert.equal(f.sends(), 0);
  const fresh = f.create(), current = await fresh.card('t1');
  assert.equal(current.request_id, card.request_id);
  f.reply('(Bash completed with no output)', false);
  const receipt = await fresh.approve('t1', current.binding, current.request_id, 'allow_once');
  assert.equal(receipt.native_result, 'confirmed');
  assert.equal(f.sends(), 1);
});

test('remote recovery uses only the read-only helper and rejects mismatched receipts', async () => {
  const binding = 'a'.repeat(64), request = 'b'.repeat(64);
  const receipt = {binding, request_id:request, action:'question', submission:'unconfirmed',
    native_result:'confirmed', native_outcome:'ran', native_answer_match:true};
  let value = {...receipt, native_answer:{color:['private']}, keys:['1'], prompt:'private'};
  const c = new HerdrClient({hc:async args => {
    assert.deepEqual(args, ['exec','--json','--timeout','90','--on','worker','--','herdr-tools',
      'interaction-receipt','t1','--binding='+binding,'--request='+request]);
    return {code:0, stdout:Buffer.from(JSON.stringify({protocol:1,ok:true,result:{receipt:value}})).toString('base64')};
  }});
  assert.deepEqual(await c.interactionReceipt('worker/t1',binding,request),receipt);
  value = {...receipt, binding:'c'.repeat(64)};
  await assert.rejects(c.interactionReceipt('worker/t1',binding,request),isCode('unavailable'));
  value = {...receipt, native_answer_match:false};
  await assert.rejects(c.interactionReceipt('worker/t1',binding,request),isCode('unavailable'));
  value = null;
  assert.equal(await c.interactionReceipt('worker/t1',binding,request),null);
});

test('pre-key checkpoint recovers exact Answer without emitting keys on lookup',async t=>{
  const f=await fixture(t,codex,'codex'), c=f.create();
  const card=await c.card('t1');
  let entered,release;
  const ready=new Promise(r=>{entered=r;}), held=new Promise(r=>{release=r;});
  const nativeOutput=(call_id,label)=>JSON.stringify({type:'response_item',payload:{
    type:'function_call_output',call_id,output:JSON.stringify({answers:{color:{answers:[label]}}})
  }})+'\n';
  f.onKeys(async()=>{entered();await held;throw Error('lost key response');});
  const pending=c.answer('t1',card.binding,card.request_id,[{question_id:'color',picks:[1]}]);
  try {
    await ready;
    const fresh=f.create(), read=()=>fresh.interactionReceipt('t1',card.binding,card.request_id);
    await appendFile(f.path,nativeOutput('call_other','Blue'));
    assert.equal((await read()).native_result,'pending');
    await appendFile(f.path,nativeOutput('call_x','Blue'));
    const r=await read();
    assert.equal(r.native_result,'confirmed');
    assert.equal(r.native_answer_match,true);
    assert.equal('native_answer' in r,false);
    assert.equal(await fresh.interactionReceipt('t2',card.binding,card.request_id),null);
    assert.equal(f.sends(),1);
  }finally{release();await pending;}
});

test('restart recovery refuses a different Answer or a reused native call id',async t=>{
  const f=await fixture(t,codex,'codex'), c=f.create();
  const card=await c.card('t1');
  let entered,release;
  const ready=new Promise(r=>{entered=r;}), held=new Promise(r=>{release=r;});
  f.onKeys(async()=>{entered();await held;throw Error('lost key response');});
  const pending=c.answer('t1',card.binding,card.request_id,[{question_id:'color',picks:[1]}]);
  try {
    await ready;
    await appendFile(f.path,JSON.stringify({type:'response_item',payload:{
      type:'function_call_output',call_id:'call_x',output:'{"answers":{"color":{"answers":["Red"]}}}'
    }})+'\n');
    const read=()=>f.create().interactionReceipt('t1',card.binding,card.request_id);
    assert.equal((await read()).native_result,'unknown');
    assert.equal((await read()).native_answer_match,false);
    await appendFile(f.path,JSON.stringify({type:'response_item',payload:{
      type:'function_call',name:'request_user_input',call_id:'call_x',arguments:codexQuestion.text
    }})+'\n');
    assert.equal((await read()).native_result,'unknown');
    assert.equal((await read()).native_answer_match,null);
    assert.equal(f.sends(),1);
  }finally{release();await pending;}
});
