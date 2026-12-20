import type { ChildProcess } from 'node:child_process';

/** Signal delivery is not proof the old native writer exited. */
export async function waitForWriterExit(child:ChildProcess):Promise<void>{
  if(child.exitCode!==null || child.signalCode!==null || child.pid===undefined)return;
  await new Promise<void>((resolve,reject)=>{
    const onExit=()=>{clearTimeout(timer);resolve();};
    const timer=setTimeout(()=>{
      child.removeListener('exit',onExit);
      reject(new Error('native writer exit unconfirmed'));
    },5_000);
    child.once('exit',onExit);
    child.kill();
  });
}
