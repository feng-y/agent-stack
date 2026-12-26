import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

/** `started` tells this process from a later one with the same pid; null when it could not be read. */
export type NativeProcess = { pid: number; started: string | null };

function read(pid: number): { zombie: boolean; started: string } | undefined {
  try {
    if (process.platform==='linux') {
      const stat=readFileSync('/proc/'+pid+'/stat','latin1');
      // The program name may itself contain spaces and parentheses.
      const fields=stat.slice(stat.lastIndexOf(')')+2).split(' ');
      return {zombie:fields[0]==='Z' || fields[0]==='X',
        started:readFileSync('/proc/sys/kernel/random/boot_id','utf8').trim()+':'+fields[19]};
    }
    // A fixed time zone and locale: the same process must always read the same.
    const line=execFileSync('ps',['-o','stat=','-o','lstart=','-p',String(pid)],
      {encoding:'utf8',env:{...process.env,LC_ALL:'C',TZ:'UTC'},stdio:['ignore','pipe','ignore']}).trim();
    return {zombie:line.startsWith('Z'),started:line.replace(/^\S+\s+/,'')};
  } catch { return; }
}
export function identify(pid: number): NativeProcess {
  return {pid,started:read(pid)?.started ?? null};
}
/** True only when this exact process can no longer run; an unreadable one counts as running. */
export function processGone(pid: number, started: string | null): boolean {
  try { process.kill(pid,0); }
  catch (error) { if ((error as NodeJS.ErrnoException).code==='ESRCH') return true; }
  const now=read(pid);
  return now!==undefined && (now.zombie || (started!==null && now.started!==started));
}
