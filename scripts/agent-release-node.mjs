import {readFileSync,lstatSync,realpathSync,unlinkSync} from 'node:fs';
import {join,resolve,relative,isAbsolute} from 'node:path';
import {execFileSync} from 'node:child_process';

const [op,input]=process.argv.slice(2);
try{
  if(!input||!['status','remove'].includes(op))throw Error('usage: agent-release-node.mjs status|remove PREFIX');
  const prefix=resolve(input),st=lstatSync(prefix);
  if(!st.isDirectory()||st.isSymbolicLink()||realpathSync(prefix)!==prefix)throw Error('expected real managed prefix');
  const marker=join(prefix,'.agent-release-node.json');
  if(!lstatSync(marker).isFile()||lstatSync(marker).isSymbolicLink())throw Error('invalid managed prefix marker');
  const m=JSON.parse(readFileSync(marker,'utf8'));
  if(m.schema!==1||m.herdrProtocol!==1||!/^[0-9a-f]{40}$/.test(m.sourceCommit)||
     !/^[0-9a-f]{64}$/.test(m.herdrSha256)||!/^[0-9a-f]{64}$/.test(m.hoopoeSha256))throw Error('invalid managed prefix marker');
  const packages=['herdr-tools','hoopoe-core'];
  for(const name of packages){
    const path=join(prefix,'node_modules/@feng-y',name),actual=realpathSync(path),rel=relative(prefix,actual);
    if(actual!==path||rel.startsWith('../')||isAbsolute(rel))throw Error('managed package path changed');
    const pkg=JSON.parse(readFileSync(join(path,'package.json'),'utf8'));
    if(pkg.name!=='@feng-y/'+name)throw Error('managed package changed');
    if(name==='herdr-tools'&&pkg.version!==m.herdrVersion)throw Error('installed helper version changed');
  }
  const cli=join(prefix,'node_modules/.bin/herdr-tools');
  if(realpathSync(cli)!==join(prefix,'node_modules/@feng-y/herdr-tools/dist/cli.js'))throw Error('managed CLI changed');
  const v=JSON.parse(execFileSync(cli,['version'],{encoding:'utf8',timeout:5000}));
  if(!v.ok||v.result.protocol!==m.herdrProtocol||v.result.version!==m.herdrVersion)throw Error('installed protocol/version mismatch');
  if(op==='status')console.log(JSON.stringify({state:'installed',prefix,provenance:m,helper:v.result}));
  else{
    execFileSync('npm',['uninstall','--prefix',prefix,'--offline','--ignore-scripts','--no-audit','--no-fund',...packages.map(n=>'@feng-y/'+n)],{stdio:'inherit'});
    unlinkSync(marker);
    console.log(JSON.stringify({state:'removed',prefix}));
  }
}catch(e){console.error('agent release node: '+e.message);process.exitCode=1;}
