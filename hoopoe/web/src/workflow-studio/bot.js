// Workflow Bot through the Core. It proposes; app.js compiles the proposal and the person applies it.
import { call, newKey } from './api.js';

/** `check` returns the compile errors of a definition. A proposal that fails goes back once, with its errors. */
export async function ask({ text, draft, history, check }) {
  const [choice, model] = JSON.parse(document.querySelector('[data-model-picker]').value || '["",""]');
  const send = (text, history) => call('chat', { request: newKey(), text, draft: JSON.stringify(draft), history: JSON.stringify(history), choice, model });
  let answer = await send(text, history), errors = answer.workflow ? check(answer.workflow) : [];
  const remembered = answer.remembered;
  if (errors.length) {
    answer = await send('你上一次给出的定义没有通过编译，请修正后重新给出完整定义。\n原要求：' + text + '\n编译错误：' + errors.join('；') + '\n上一次的定义：' + JSON.stringify(answer.workflow), history);
    remembered.push(...answer.remembered);
    errors = answer.workflow ? check(answer.workflow) : [];
  }
  return { ...answer, remembered, errors };
}

const dialog = document.getElementById('memory'), list = document.getElementById('memoryList');
async function showMemory() {
  list.textContent = '正在读取…';
  if (!dialog.open) dialog.showModal();
  try {
    const { notes } = await call('memory');
    list.replaceChildren(...notes.map(note => {
      const row = document.createElement('div'), text = document.createElement('span'), remove = document.createElement('button');
      row.className = 'memory-row'; text.textContent = note.text; remove.textContent = '删除'; remove.setAttribute('aria-label', '删除记忆：' + note.text);
      remove.onclick = async () => { remove.disabled = true; try { await call('memory/forget', { note: note.id }); await showMemory(); } catch (e) { list.textContent = e.message; } };
      row.append(text, remove);
      return row;
    }));
    if (!notes.length) list.textContent = '还没有记住任何内容。在 Chat 里说「记住……」即可。';
  } catch (e) { list.textContent = e.message; }
}
document.querySelectorAll('[data-memory]').forEach(b => { b.onclick = showMemory; });
document.getElementById('memoryClose').onclick = () => dialog.close();
