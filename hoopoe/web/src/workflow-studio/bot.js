// The Workflow Bot proposes and the person applies.
import { call, newKey } from './api.js';

/** The service compiles what the Bot proposes; `workflow` is set only when it is valid. */
export function ask({ text, draft, history }) {
  const [choice, model] = JSON.parse(document.querySelector('[data-model-picker]').value || '["",""]');
  return call('workflow/chat', { request: newKey(), text, draft, history, choice, model });
}

const dialog = document.getElementById('memory'), list = document.getElementById('memoryList');
async function showMemory() {
  list.textContent = '正在读取…';
  if (!dialog.open) dialog.showModal();
  try {
    const { notes } = await call('bots/workflow-bot');
    list.replaceChildren(...notes.map(note => {
      const row = document.createElement('div'), text = document.createElement('span'), remove = document.createElement('button');
      row.className = 'memory-row'; text.textContent = note.text; remove.textContent = '删除'; remove.setAttribute('aria-label', '删除记忆：' + note.text);
      remove.onclick = async () => { remove.disabled = true; try { await call('bots/workflow-bot/forget', { note: note.id }); await showMemory(); } catch (e) { list.textContent = e.message; } };
      row.append(text, remove);
      return row;
    }));
    if (!notes.length) list.textContent = '还没有记住任何内容。在 Chat 里说「记住……」即可。';
  } catch (e) { list.textContent = e.message; }
}
document.querySelectorAll('[data-memory]').forEach(b => { b.onclick = showMemory; });
document.getElementById('memoryClose').onclick = () => dialog.close();
