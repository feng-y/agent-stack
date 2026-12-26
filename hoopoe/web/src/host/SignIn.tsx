import { useEffect, useState } from 'react';
import { peers, requestLogin } from '../api/http.ts';
import { CopyButton } from '../components/ui.tsx';
import './sign-in.css';

const COMMAND = 'hoopoe-core open';

export function SignIn() {
  const [code, setCode] = useState('');
  const [error, setError] = useState('');
  const local = location.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(location.hostname);
  useEffect(() => {
    const abort = new AbortController(), timer = setInterval(() => { void peers.list(abort.signal).catch(() => {}); }, 3000);
    return () => { abort.abort(); clearInterval(timer); };
  }, []);
  async function login() {
    const digits = String(crypto.getRandomValues(new Uint32Array(1))[0]! % 1000000).padStart(6, '0');
    setCode(digits);
    setError('');
    try { await requestLogin(digits); }
    catch (e) { setError(e instanceof Error ? e.message : '暂时无法登录，请重试。'); }
    finally { setCode(''); }
  }
  return <main className="sign-in"><div>
    <h1>登录 Hoopoe</h1>
    {local ? <>
      {code ? <div role="status"><p>请在本机的确认窗口输入以下六位数字。</p>
        <strong>{code}</strong><p>确认码在一分钟内有效。登录后会回到当前页面。</p></div>
        : <><p>Hoopoe 会在这台电脑上请求确认。登录后会回到当前页面。</p>
          <button className="ct-button" type="button" onClick={() => void login()}>请求登录</button></>}
      {error && <p role="alert">{error}</p>}
    </> : <p>请使用管理员提供的登录链接访问这个工作区。</p>}
    {local && <details><summary>没有看到确认窗口？</summary>
      <p>你也可以在运行 Hoopoe 的电脑上执行以下命令，在默认浏览器中登录。</p>
      <p className="sign-in-command"><code>{COMMAND}</code><CopyButton text={COMMAND} label="复制命令"/></p>
    </details>}
  </div></main>;
}
