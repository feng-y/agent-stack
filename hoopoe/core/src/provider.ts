import { lstat, mkdir, mkdtemp, rename, rm, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

export async function addProvider(catalog: string, input: Record<string, string>) {
  const {name, url, protocol, token, models} = input;
  if (!name || !/^[a-z][a-z0-9_-]{0,23}$/.test(name)) return {error:'名称用小写字母开头，可含数字、- 和 _，最多 24 个字符。'};
  const kind = protocol === 'responses' ? 'codex' : protocol === 'anthropic' ? 'claude-code' : '';
  if (!kind) return {error:'请选择协议。'};
  const base = url && URL.parse(url);
  if (!base || !/^https?:\/\//i.test(url) || /[\\?#@\s]/.test(url) ||
      (base.protocol !== 'https:' && !['localhost','127.0.0.1','[::1]'].includes(base.hostname)))
    return {error:'请填写 HTTPS Base URL。仅本机允许 HTTP。URL 不能含凭据、查询参数或片段。'};
  if (!token || !/^[!-~]{1,4096}$/.test(token)) return {error:'请填写有效的 Token。'};
  const ids = [...new Set(models?.trim().split(/[,，\s]+/))];
  if (!ids.length || ids.length > 100 || ids.some(id => !/^[a-zA-Z0-9][a-zA-Z0-9._:/@+\[\]-]{0,159}$/.test(id)))
    return {error:'请填写模型 ID，多个模型用逗号分隔。'};
  const root = join(catalog, '.providers');
  await mkdir(root, {recursive:true, mode:0o700});
  const info = await lstat(root);
  if (!info.isDirectory() || info.uid !== process.getuid?.() || info.mode & 0o077) return {error:'Provider 目录权限异常。'};
  const stage = await mkdtemp(join(root,'.new-'));
  try {
    await writeFile(join(stage,'token'), token, {mode:0o600});
    await writeFile(join(stage,'config.json'), JSON.stringify({url:base.href.replace(/\/+$/, ''), kind, models:ids}), {mode:0o600});
    await rename(stage, join(root,name));
    return {saved:name};
  } catch (error) {
    await rm(stage, {recursive:true, force:true});
    if (['EEXIST','ENOTEMPTY'].includes((error as NodeJS.ErrnoException).code ?? '')) return {error:'名称已使用，请换一个名称。'};
    throw error;
  }
}
