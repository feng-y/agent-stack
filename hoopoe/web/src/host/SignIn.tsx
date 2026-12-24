import { useEffect } from 'react';
import { peers } from '../api/http.ts';
import { CopyButton } from '../components/ui.tsx';
import './sign-in.css';

const COMMAND = 'hoopoe-core open';
/** In place of every page while this browser is not signed in. Signing in from the terminal brings the page back by itself. */
export function SignIn() {
  useEffect(() => {
    const abort = new AbortController(), timer = setInterval(() => { void peers.list(abort.signal).catch(() => {}); }, 3000);
    return () => { abort.abort(); clearInterval(timer); };
  }, []);
  return <main className="sign-in"><div>
    <h1>需要重新登录</h1>
    <p>在运行 Hoopoe 的电脑上打开终端，执行：</p>
    <p className="sign-in-command"><code>{COMMAND}</code><CopyButton text={COMMAND} label="复制命令"/></p>
    <p>浏览器会打开一个已登录的新页面，这一页也会自动恢复。</p>
    <small>直接输入网址不会带上登录，这样同一台电脑上的其他人就进不来。</small>
  </div></main>;
}
