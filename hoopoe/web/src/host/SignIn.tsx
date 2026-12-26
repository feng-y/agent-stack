import { useEffect, useState } from 'react';
import { openLocalCore, peers, requestLogin } from '../api/http.ts';
import { CopyButton } from '../components/ui.tsx';
import './sign-in.css';

const COMMAND = 'hoopoe-core open';

export function SignIn() {
  const [opening, setOpening] = useState(false);
  const [opened, setOpened] = useState(false);
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const local = location.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(location.hostname);
  useEffect(() => {
    const abort = new AbortController(), timer = setInterval(() => { void peers.list(abort.signal).catch(() => {}); }, 3000);
    return () => { abort.abort(); clearInterval(timer); };
  }, []);
  async function connect() {
    setOpening(true);
    setError('');
    try {
      await openLocalCore();
      setOpened(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : '无法连接本机 Core。');
    } finally { setOpening(false); }
  }
  async function login() {
    const digits = String(crypto.getRandomValues(new Uint32Array(1))[0]! % 1000000).padStart(6, '0');
    setCode(digits);
    setError('');
    try { await requestLogin(digits); }
    catch (e) { setError(e instanceof Error ? e.message : '暂时无法登录，请重试。'); }
    finally { setCode(''); }
  }
  return <main className="sign-in"><div>
    <h1>{local ? '连接本机 Hoopoe Core' : '登录 Hoopoe'}</h1>
    {local ? <>
      <p>Hoopoe Core 会在这台电脑的默认浏览器中打开工作台。</p>
      <button className="ct-button" type="button" disabled={opening || Boolean(code)} onClick={() => void connect()}>
        {opening ? '正在连接…' : '连接本机 Core'}
      </button>
      {opened && <p role="status">请查看默认浏览器。如果你用的是同一个浏览器，当前页面会自动恢复。</p>}
      {error && <p role="alert">{error}</p>}
      <details>
        <summary>使用其他浏览器或无法打开工作台</summary>
        {code ? <div role="status"><p>请在本机确认窗口输入以下六位数字。</p>
          <strong>{code}</strong><p>确认码在一分钟内有效。</p></div>
          : <button className="ct-button" type="button" disabled={opening} onClick={() => void login()}>在本机确认当前浏览器</button>}
        <p>也可以在运行 Hoopoe Core 的电脑上执行</p>
        <p className="sign-in-command"><code>{COMMAND}</code><CopyButton text={COMMAND} label="复制命令"/></p>
      </details>
    </> : <p>请使用管理员提供的登录链接访问这个工作区。</p>}
  </div></main>;
}
