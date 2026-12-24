// The model Chat uses, chosen from what this Core can really run. One choice for both composers, kept in this browser.
// shortcut: reads the local Core only, pass the workspace once Workflow has its own service.
const KEY = 'wf-chat-model', pickers = [...document.querySelectorAll('[data-model-picker]')];
const show = (options, disabled) => pickers.forEach(p => { p.replaceChildren(...options.map(o => o.cloneNode(true))); p.disabled = disabled; });
const say = text => show([new Option(text, '')], true);
const group = choice => {
  const element = document.createElement('optgroup');
  element.label = choice.name + (choice.ready ? '' : '（不可用）');
  element.disabled = !choice.ready;
  const own = choice.modelPolicy === 'required' ? [] : [{ id: '', label: choice.modelPolicy === 'hidden' ? '由命令决定' : '默认模型' }];
  element.append(...[...own, ...choice.models].map(m => new Option(choice.name + ' · ' + m.label, JSON.stringify([choice.id, m.id]))));
  return element;
};

async function load() {
  say('正在读取模型…');
  let choices;
  try {
    const response = await fetch('./api/chief/v1/machines/local/runtime-choices', { credentials: 'same-origin' });
    if (!response.ok) throw Error(String(response.status));
    ({ choices } = await response.json());
  } catch { say('模型暂不可读'); return; }
  // Only entries the Bot component can run as they are.
  const groups = choices.filter(c => ['native:claude-code', 'native:codex'].includes(c.id)).map(group).filter(g => g.children.length);
  if (!groups.some(g => !g.disabled)) { say('没有可用的模型'); return; }
  show([new Option('自动选择模型', ''), ...groups], false);
  let saved = '';
  try { saved = localStorage.getItem(KEY) ?? ''; } catch {}
  // A model that is gone or no longer ready falls back to automatic, and the picker shows it.
  const usable = groups.some(g => !g.disabled && [...g.children].some(o => o.value === saved));
  pickers.forEach(p => { p.value = usable ? saved : ''; });
}

pickers.forEach(p => p.addEventListener('change', () => {
  pickers.forEach(other => { other.value = p.value; });
  try { localStorage.setItem(KEY, p.value); } catch {}
}));
void load();
