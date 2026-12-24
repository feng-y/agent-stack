// `workflow/...` and `bots/...`, through the Core that authenticates this browser.
export async function call(path, body) {
  let response;
  try {
    response = await fetch('./api/chief/v1/apps/' + path, body === undefined ? { credentials: 'same-origin' }
      : { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  } catch { throw Error('没有连上 Hoopoe Core，请重新读取。'); }
  const value = await response.json().catch(() => null);
  if (response.status === 401) throw Error('登录已失效。请重新打开工作台链接。');
  if (!response.ok || !value) throw Error(value?.error?.message ?? 'Hoopoe Core 没有返回结果，请重新读取。');
  return value;
}
export const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('');
export const escape = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
