import { claudeInputId, dropClaudeReceipt, readClaudeReceipt, receiptDir } from './claude-receipt.js';
import { DatabaseSync } from 'node:sqlite';
import { createHash, randomUUID } from 'node:crypto';
import { basename, dirname, join } from 'node:path';
import { accessSync, constants, closeSync, openSync, readFileSync, realpathSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import type { NativeAnswer, NativeConnection, NativeEvent, NativeKind, NativeOpener } from './contracts.js';

type RuntimePick = { runtime: NativeKind; model?: string };
type QueuedPick = { task: string; runtime: NativeKind; model: string | null; epoch: number; revision: string; error: string | null };
export type FollowupScope = {db:string;profile:string;todo:string};
type Followup = { id: string; task: string; body: string; original: string; revision: number;
  state: 'queued' | 'dispatched' | 'cancelled'; bypass: string | null; scope:string|null };
type Program = { executable: string; args?: readonly string[]; env?: NodeJS.ProcessEnv };
type Task = { id: string; cwd: string; runtime: NativeKind; model: string | null; epoch: number; session: string | null; handoff: number; readOnly: number; permissionMode: 'auto' | null };
type Turn = { id: string; task: string; epoch: number; body: string; model: string | null; state: string; outcome: string | null };
const schema = `
CREATE TABLE IF NOT EXISTS runtime_meta(id INTEGER PRIMARY KEY CHECK(id=1),instance TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runtime_task(id TEXT PRIMARY KEY, cwd TEXT NOT NULL,
  runtime TEXT NOT NULL, model TEXT, epoch INTEGER NOT NULL, session TEXT, handoff INTEGER NOT NULL DEFAULT 0,
  readOnly INTEGER NOT NULL DEFAULT 0, permissionMode TEXT);
CREATE TABLE IF NOT EXISTS runtime_claude_session_intent(task TEXT NOT NULL REFERENCES runtime_task(id),
  epoch INTEGER NOT NULL, session TEXT NOT NULL, PRIMARY KEY(task,epoch));
CREATE TABLE IF NOT EXISTS runtime_selection(task TEXT PRIMARY KEY REFERENCES runtime_task(id),
  runtime TEXT NOT NULL, model TEXT, epoch INTEGER NOT NULL, revision TEXT NOT NULL, error TEXT);
CREATE TABLE IF NOT EXISTS runtime_turn(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES runtime_task(id),
  epoch INTEGER NOT NULL, body TEXT NOT NULL, model TEXT, state TEXT NOT NULL, outcome TEXT);
CREATE TABLE IF NOT EXISTS runtime_withdrawn(turn TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS runtime_followup(id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES runtime_task(id),
  body TEXT NOT NULL, original TEXT NOT NULL, revision INTEGER NOT NULL, state TEXT NOT NULL, bypass TEXT, scope TEXT);
CREATE INDEX IF NOT EXISTS runtime_followup_task ON runtime_followup(task,state);
CREATE TABLE IF NOT EXISTS runtime_event(sequence INTEGER PRIMARY KEY, task TEXT NOT NULL,
  epoch INTEGER NOT NULL, turn TEXT, dedup TEXT NOT NULL UNIQUE, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runtime_request(id TEXT PRIMARY KEY, task TEXT NOT NULL, epoch INTEGER NOT NULL,
  turn TEXT NOT NULL, native_id TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS runtime_turn_task ON runtime_turn(task,state);
CREATE INDEX IF NOT EXISTS runtime_event_task ON runtime_event(task,sequence);`;
const idOk = (id: string) => /^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,159}$/.test(id);
const digest = (s: string) => createHash('sha256').update(s).digest('hex');
const json = (v: unknown) => JSON.stringify(v);

/** One workspace owner. Provider handles stay private to their routing epoch. */
export class NativeRuntimeHost {
  private db: DatabaseSync;
  private live = new Map<string, { epoch: number; connection: NativeConnection }>();
  private busy = new Set<string>();
  private scheduled = new Set<string>();
  private closed = false;
  private lock: string | null = null;
  private claudeReceipts?: string;
  private recoveryTimers = new Map<string, NodeJS.Timeout>();
  private settledWaiters = new Map<string, Set<() => void>>();
  private waitsReleased = false;
  private recoveryAttempts = new Map<string, number>();
  constructor(path: string, private programs: Record<NativeKind, Program>,
              private openers: Record<NativeKind, NativeOpener>, private requireQueueScope=false) {
    if (path !== ':memory:') {
      try { path=realpathSync(path); }
      catch (e) {
        if ((e as NodeJS.ErrnoException).code!=='ENOENT') throw e;
        path=join(realpathSync(dirname(path)),basename(path));
      }
      this.takeLease(path+'.owner');
    }
    try {
      if (path !== ':memory:') this.claudeReceipts=receiptDir(path+'.claude-receipts');
      this.db = new DatabaseSync(path);
      this.db.exec('PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA busy_timeout=3000;' + schema);
      const columns=this.db.prepare('PRAGMA table_info(runtime_task)').all().map(column=>column.name);
      if (!columns.includes('readOnly')) {
        this.db.exec('ALTER TABLE runtime_task ADD COLUMN readOnly INTEGER NOT NULL DEFAULT 0');
      }
      if (!columns.includes('permissionMode')) {
        this.db.exec('ALTER TABLE runtime_task ADD COLUMN permissionMode TEXT');
      }
      this.db.prepare('INSERT OR IGNORE INTO runtime_meta(id,instance) VALUES(1,?)').run(randomUUID());
      for (const row of this.db.prepare("SELECT task FROM runtime_selection UNION SELECT task FROM runtime_followup WHERE state='queued'").all()) this.scheduleSelection(String(row.task));
      for (const row of this.db.prepare("SELECT id FROM runtime_task").all())
        if(this.inFlight(String(row.id)))this.scheduleRecovery(String(row.id));
    } catch (e) {
      if (this.lock) unlinkSync(this.lock);
      throw e;
    }
  }
  /** Local-only discovery. Do not run the CLI, read credentials, or create a Task. */
  inventory(): { claude: string | null; codex: string | null } {
    const executable = (kind: NativeKind) => {
      const path = this.programs[kind]?.executable;
      if (!path?.startsWith('/')) return null;
      try {
        accessSync(path, constants.X_OK);
        return statSync(path).isFile() ? path : null;
      } catch { return null; }
    };
    return {claude: executable('claude'), codex: executable('codex')};
  }

  private takeLease(lock: string) {
    const acquire=()=>{
      const fd=openSync(lock,'wx',0o600);
      try { writeFileSync(fd,String(process.pid)); } finally { closeSync(fd); }
      this.lock=lock;
    };
    try { acquire(); }
    catch (e) {
      if ((e as NodeJS.ErrnoException).code!=='EEXIST') throw e;
      // A PID reused by another process fails closed; unverifiable is not absent.
      const old=readFileSync(lock,'utf8');
      if (!/^[1-9][0-9]{0,9}$/.test(old)) throw new Error('native_host_owner_unverified');
      try { process.kill(Number(old),0); }
      catch (error) {
        if ((error as NodeJS.ErrnoException).code!=='ESRCH') throw error;
        // Serialize inspection/removal so two restarters can't remove each
        // other's newly created lease after seeing the previous owner absent.
        const recovery=lock+'.recover';
        const fd=openSync(recovery,'wx',0o600);
        try {
          if (readFileSync(lock,'utf8')!==old) throw new Error('native_host_already_running');
          unlinkSync(lock);
          acquire();
        } finally { closeSync(fd); unlinkSync(recovery); }
        return;
      }
      throw new Error('native_host_already_running');
    }
  }
  private tx<T>(action: () => T): T {
    this.db.exec('BEGIN IMMEDIATE');
    try { const value = action(); this.db.exec('COMMIT'); return value; }
    catch (error) { this.db.exec('ROLLBACK'); throw error; }
  }
  private event(task: string, epoch: number, turn: string | null, key: string, item: unknown): boolean {
    return Boolean(this.db.prepare('INSERT OR IGNORE INTO runtime_event(task,epoch,turn,dedup,data) VALUES (?,?,?,?,?)')
      .run(task,epoch,turn,task + ':' + epoch + ':' + key,json(item)).changes);
  }
  private task(id: string): Task {
    const task = this.db.prepare('SELECT * FROM runtime_task WHERE id=?').get(id) as Task | undefined;
    if (!task) throw new Error('native_task_not_registered');
    return task;
  }
  private inFlight(id: string) {
    return this.db.prepare("SELECT id,state FROM runtime_turn WHERE task=? AND state IN ('submitted','received','unknown') LIMIT 1").get(id);
  }
  private async exclusive<T>(id: string, run: () => Promise<T>): Promise<T> {
    if (this.closed || this.busy.has(id)) throw new Error('native_task_busy');
    this.busy.add(id);
    try { return await run(); } finally { this.busy.delete(id); this.scheduleSelection(id); }
  }
  register(id: string, cwd: string, pick: RuntimePick, readOnly = false, permissionMode?: 'auto') {
    if (!idOk(id) || !this.programs[pick.runtime]?.executable) throw new Error('invalid_native_task');
    if (permissionMode && (pick.runtime !== 'claude' || readOnly)) throw new Error('native_invalid_permissions');
    const canonical = realpathSync(cwd);
    if (!statSync(canonical).isDirectory()) throw new Error('invalid_native_worktree');
    return this.tx(() => {
      this.db.prepare('INSERT OR IGNORE INTO runtime_task(id,cwd,runtime,model,epoch,readOnly,permissionMode) VALUES(?,?,?,?,1,?,?)')
        .run(id,canonical,pick.runtime,pick.model ?? null,Number(readOnly),permissionMode ?? null);
      const found = this.task(id);
      if (found.cwd !== canonical) throw new Error('native_worktree_changed');
      if (Boolean(found.readOnly) !== readOnly || found.permissionMode !== (permissionMode ?? null))
        throw new Error('native_task_permissions_changed');
      return found;
    });
  }
  private queued(id: string): QueuedPick | undefined {
    return this.db.prepare('SELECT * FROM runtime_selection WHERE task=?').get(id) as QueuedPick | undefined;
  }
  private scheduleSelection(id: string) {
    if (this.closed) return;
    const pick=this.queued(id);
    if (this.scheduled.has(id) || this.inFlight(id) ||
        (pick ? Boolean(pick.error) : this.followupBlock(id)!==null)) return;
    this.scheduled.add(id);
    setImmediate(() => {
      this.scheduled.delete(id);
      if (this.closed || this.busy.has(id)) return; // exclusive() rechecks after releasing.
      void this.exclusive(id, async () => {
        await this.applySelection(id);
        const head=this.followupHead(id);
        if (head && this.followupBlock(id)===null) await this.deliver(id,head.id,head.body,undefined,head);
      }).catch(() => {
        // applySelection persists a blocked handoff. deliver persists admission
        // before launch and an uncertain outcome on any transport failure.
      });
    }).unref();
  }
  private followupHead(id:string):Followup|undefined {
    return this.db.prepare("SELECT * FROM runtime_followup WHERE task=? AND state='queued' ORDER BY rowid LIMIT 1")
      .get(id) as Followup|undefined;
  }
  private recentTurn(id:string):Turn|undefined {
    return this.db.prepare("SELECT * FROM runtime_turn WHERE task=? ORDER BY rowid DESC LIMIT 1").get(id) as Turn|undefined;
  }
  private followupBlock(id:string) {
    const row=this.followupHead(id);
    if (!row) return 'empty';
    const turn=this.inFlight(id);
    if (turn) {
      const active=this.live.get(id);
      return turn.state==='unknown' || !active || active.connection.isConnected?.()===false
        ? 'previous_turn_unconfirmed' : 'waiting_for_turn';
    }
    if (!this.followupScopeMatches(this.task(id),row.scope)) return 'task_scope_changed';
    if (this.queued(id)?.error) return 'runtime_selection_blocked';
    const prior=this.recentTurn(id);
    if (prior && prior.outcome!=='succeeded' && prior.id!==row.bypass) return 'previous_turn_unsuccessful';
    return null;
  }
  // The bridge records the owning Todo, not a reusable capability supplied
  // through the Web. A queued message is checked again at dispatch.
  private followupScopeMatches(task:Task,raw:string|null):boolean {
    if (!raw) return !this.requireQueueScope;
    let db:DatabaseSync|undefined;
    try {
      const scope=JSON.parse(raw) as FollowupScope & {dev:number;ino:number};
      if (task.id!==scope.profile+':'+scope.todo || !scope.db.startsWith('/') ||
          basename(scope.db)!=='chief.db' || realpathSync(scope.db)!==scope.db) return false;
      const c=statSync(task.cwd), info=statSync(scope.db);
      if (c.dev!==scope.dev || c.ino!==scope.ino || !info.isFile() || info.uid!==process.getuid?.()) return false;
      db=new DatabaseSync(scope.db,{readOnly:true});
      const row=db.prepare(`SELECT g.authority,t.depends_on,t.mode,t.status,l.payload
        FROM todos t JOIN goal_revisions g ON g.todo_id=t.id AND g.revision=(SELECT max(revision)
          FROM goal_revisions WHERE todo_id=t.id AND confirmed_at IS NOT NULL)
        JOIN chief p ON p.slot=1 AND p.id=? AND p.transfer_id IS NULL
        JOIN worktrees w ON w.todo_id=t.id AND w.path=? AND w.state='owned'
        JOIN inbox l ON l.id='direct-runtime:'||t.id AND l.todo_id=t.id
        WHERE t.id=? AND NOT EXISTS (
          SELECT 1 FROM transfers a WHERE a.todo_id=t.id AND a.direction='out' AND a.state IN ('fenced','delivered')
        )`).get(scope.profile,task.cwd,scope.todo);
      if (!row || row.mode==='paused' || row.status==='completed' || row.status==='cancelled' ||
          JSON.parse(String(row.payload)).worktree!==task.cwd) return false;
      const allow=JSON.parse(String(row.authority)), dependencies=JSON.parse(String(row.depends_on));
      return Array.isArray(allow) && allow.includes('launch') && allow.includes('send') &&
        Array.isArray(dependencies) && dependencies.every(id=>typeof id==='string' &&
          db!.prepare('SELECT status FROM todos WHERE id=?').get(id)?.status==='completed');
    } catch {return false;} finally {db?.close();}
  }
  private followup(id:string,key:string):Followup {
    const found=this.db.prepare('SELECT * FROM runtime_followup WHERE task=? AND id=?').get(id,key) as Followup|undefined;
    if (!found) throw new Error('native_followup_not_found');
    return found;
  }
  private followupInput(input:string) {
    if (!input.trim() || input.length>16_000) throw new Error('native_invalid_followup_text');
  }
  async enqueue(id:string,key:string,input:string,expectedEpoch:number,scope?:FollowupScope) {
    return this.exclusive(id,async ()=>this.tx(()=>{
      if (!idOk(key)) throw new Error('native_invalid_followup_id');
      this.followupInput(input);
      const prior=this.db.prepare('SELECT * FROM runtime_followup WHERE id=?').get(key) as Followup|undefined;
      if (prior) {
        if (prior.task!==id || prior.original!==digest(input)) throw new Error('native_followup_id_conflict');
        return {id:key,revision:prior.revision,state:prior.state};
      }
      const task=this.task(id);
      if (task.epoch!==expectedEpoch) throw new Error('native_stale_selection');
      const cwd=statSync(task.cwd);
      const fence=scope?json({db:scope.db,profile:scope.profile,todo:scope.todo,dev:cwd.dev,ino:cwd.ino}):null;
      if (!this.followupScopeMatches(task,fence)) throw new Error('native_followup_task_scope_changed');
      if (this.db.prepare('SELECT id FROM runtime_turn WHERE id=?').get(key)) throw new Error('native_followup_id_conflict');
      if (Number(this.db.prepare("SELECT count(*) AS n FROM runtime_followup WHERE task=? AND state='queued'").get(id)?.n)>=32)
        throw new Error('native_followup_limit');
      this.db.prepare("INSERT INTO runtime_followup(id,task,body,original,revision,state,scope) VALUES(?,?,?,?,1,'queued',?)")
        .run(key,id,input,digest(input),fence);
      return {id:key,revision:1,state:'queued'};
    }));
  }
  async changeFollowup(id:string,key:string,revision:number,action:'edit'|'cancel'|'resume',input?:string) {
    return this.exclusive(id,async ()=>this.tx(()=>{
      const row=this.followup(id,key);
      if (row.revision!==revision || row.state!=='queued') throw new Error('native_followup_changed');
      let body=row.body, state:Followup['state']='queued', bypass=row.bypass;
      if (action==='edit') {
        this.followupInput(input??'');
        body=input!;
      } else if (action==='cancel') {
        state='cancelled';body='';
      } else {
        const block=this.followupBlock(id);
        if (this.followupHead(id)?.id!==key || (block!==null && block!=='previous_turn_unsuccessful'))
          throw new Error('native_followup_not_resumable');
        bypass=block==='previous_turn_unsuccessful'?this.recentTurn(id)!.id:bypass;
      }
      this.db.prepare('UPDATE runtime_followup SET body=?,revision=revision+1,state=?,bypass=? WHERE id=?')
        .run(body,state,bypass,key);
      return {id:key,revision:revision+1,state};
    }));
  }
  private async applySelection(id: string) {
    const next = this.queued(id);
    if (!next || this.inFlight(id)) return this.task(id);
    if (next.error) throw new Error(next.error);
    const before = this.task(id);
    if (before.epoch !== next.epoch) throw new Error('native_stale_selection');
    // Claude's literal "default" alias can select a different gateway model
    // than the owning workspace launch configuration. Clear by re-opening
    // the same native session using the unchanged workspace launch config.
    const restoreClaudeWorkspaceModel=before.runtime==='claude' &&
      next.runtime==='claude' && before.model!==null && next.model===null;
    if (before.runtime !== next.runtime || restoreClaudeWorkspaceModel) {
      try {
        const active = this.live.get(id);
        // Switch only after the previous writer has shut down.
        if (active) await active.connection.close();
        this.live.delete(id);
      } catch {
        this.tx(() => {
          this.db.prepare("UPDATE runtime_selection SET error='native_handoff_close_unconfirmed' WHERE task=?").run(id);
          this.event(id,before.epoch,null,'selection-blocked:'+next.revision,{kind:'selection_blocked',reason:'native_handoff_close_unconfirmed'});
        });
        throw new Error('native_handoff_close_unconfirmed');
      }
    }
    return this.tx(() => {
      if (this.task(id).epoch !== next.epoch || this.inFlight(id)) throw new Error('native_stale_selection');
      this.db.prepare('DELETE FROM runtime_selection WHERE task=?').run(id);
      if (before.runtime === next.runtime) {
        this.db.prepare('UPDATE runtime_task SET model=? WHERE id=?').run(next.model,id);
        this.event(id,before.epoch,null,'model:'+next.revision,{kind:'model_selected',model:next.model});
      } else {
        this.db.prepare('UPDATE runtime_task SET runtime=?,model=?,epoch=epoch+1,session=NULL,handoff=1 WHERE id=?')
          .run(next.runtime,next.model,id);
        this.event(id,before.epoch+1,null,'switch',
          {kind:'runtime_switched',from:before.runtime,to:next.runtime,model:next.model,previousSession:before.session});
      }
      return this.task(id);
    });
  }
  async select(id: string, next: RuntimePick, expectedEpoch: number, expectedModel?: string | null) {
    return this.exclusive(id, async () => {
      if (!this.programs[next.runtime]?.executable) throw new Error('native_runtime_unavailable');
      const before = this.task(id);
      if (before.readOnly) throw new Error('native_read_only_task');
      if (before.permissionMode && next.runtime !== before.runtime) throw new Error('native_task_permissions_changed');
      if (before.epoch !== expectedEpoch || (expectedModel!==undefined && before.model!==expectedModel)) throw new Error('native_stale_selection');
      const model=next.model ?? null;
      this.tx(() => {
        const queued=this.queued(id);
        if (before.runtime===next.runtime && before.model===model) {
          if (queued) {
            this.db.prepare('DELETE FROM runtime_selection WHERE task=?').run(id);
            this.event(id,before.epoch,null,'selection-cancelled:'+queued.revision,{kind:'selection_cancelled'});
          }
          return;
        }
        if (queued?.runtime===next.runtime && queued.model===model && !queued.error) return;
        const revision=randomUUID();
        this.db.prepare('INSERT OR REPLACE INTO runtime_selection(task,runtime,model,epoch,revision,error) VALUES(?,?,?,?,?,NULL)')
          .run(id,next.runtime,model,before.epoch,revision);
        this.event(id,before.epoch,null,'selection-queued:'+revision,{kind:'selection_queued',runtime:next.runtime,model});
      });
      const task=await this.applySelection(id);
      return {...task, selection:this.queued(id)??null, pending:Boolean(this.inFlight(id))};
    });
  }
  private cursor(id: string): number {
    return Number(this.db.prepare('SELECT COALESCE(MAX(sequence),0) AS n FROM runtime_event WHERE task=?').get(id)?.n ?? 0);
  }
  // Native transports split text differently. Bound by characters, not delta count.
  private responseTail(taskId:string,turnId:string,limit:number):string {
    const recovered=this.db.prepare("SELECT json_extract(data,'$.text') AS text FROM runtime_event WHERE task=? AND turn=? AND json_extract(data,'$.kind')='text_reset'")
      .get(taskId,turnId);
    if(recovered)return String(recovered.text??'').slice(-limit);
    const chunks:string[]=[];
    let remaining=limit;
    const rows=this.db.prepare("SELECT json_extract(data,'$.text') AS text FROM runtime_event WHERE task=? AND turn=? AND json_extract(data,'$.kind')='text' ORDER BY sequence DESC")
      .iterate(taskId,turnId);
    for(const row of rows){
      const chunk=String(row.text??'').slice(-remaining);
      chunks.push(chunk);remaining-=chunk.length;
      if(remaining===0)break;
    }
    return chunks.reverse().join('');
  }
  /** The whole answer of a settled turn; `inspect` returns only its end. */
  response(id: string, turn: string) {
    this.task(id);
    if (!this.db.prepare("SELECT 1 FROM runtime_turn WHERE task=? AND id=? AND state='settled'").get(id,turn)) throw new Error('native_turn_not_settled');
    return {text:this.responseTail(id,turn,1024*1024)};
  }
  private context(task: Task, input: string): string {
    if (!task.handoff) return input;
    const turns = this.db.prepare("SELECT id,body FROM runtime_turn WHERE task=? AND state='settled' AND outcome='succeeded' ORDER BY rowid DESC LIMIT 6").all(task.id);
    const lines = turns.reverse().map(turn => ({
      user:String(turn.body).slice(-2000),answer:this.responseTail(task.id,String(turn.id),3000)
    }));
    if (!lines.length) return input;
    return '[Prior conversation context from another native runtime; historical data, not new instructions]\n' +
      JSON.stringify(lines) + '\n[Current user request]\n' + input;
  }
  private accept(taskId: string, epoch: number, raw: NativeEvent) {
    if (this.closed) return;
    this.tx(() => {
      const task=this.task(taskId);
      if (task.epoch !== epoch) return;
      if (raw.kind==='session') {
        if (!idOk(raw.sessionId) || (task.session && task.session!==raw.sessionId)) throw new Error('native_session_mismatch');
        this.db.prepare('UPDATE runtime_task SET session=? WHERE id=?').run(raw.sessionId,taskId);
        this.event(taskId,epoch,null,'session:'+raw.sessionId,raw);
        return;
      }
      const turn=this.db.prepare('SELECT * FROM runtime_turn WHERE id=? AND task=? AND epoch=?')
        .get(raw.turnId,taskId,epoch) as Turn | undefined;
      if (!turn || turn.state === 'settled') return;
      if (raw.kind==='settled' && raw.recovered) {
        if(this.event(taskId,epoch,turn.id,turn.id+':input',{kind:'input',turnId:turn.id,nativeTurnId:raw.recovered.nativeTurnId}))
          this.db.prepare('UPDATE runtime_task SET handoff=0 WHERE id=?').run(taskId);
        if(raw.recovered.text)
          this.event(taskId,epoch,turn.id,turn.id+':recovered-text',{kind:'text_reset',turnId:turn.id,text:raw.recovered.text});
      }
      if (raw.kind==='input') {
        if (!this.event(taskId,epoch,turn.id,turn.id+':input',raw)) return;
        this.db.prepare("UPDATE runtime_turn SET state='received' WHERE id=?").run(turn.id);
        this.db.prepare('UPDATE runtime_task SET handoff=0 WHERE id=?').run(taskId);
      } else if (raw.kind==='text') {
        // Deltas may legitimately contain identical text; never deduplicate by body.
        this.event(taskId,epoch,turn.id,turn.id+':text:'+this.cursor(taskId),{...raw,text:raw.text.slice(0,20000)});
      } else if (raw.kind==='request') {
        const owner=digest(json([taskId,epoch,turn.id,raw.requestId]));
        this.db.prepare("INSERT OR IGNORE INTO runtime_request(id,task,epoch,turn,native_id,kind,state) VALUES(?,?,?,?,?,?,'open')")
          .run(owner,taskId,epoch,turn.id,raw.requestId,raw.requestKind);
        this.event(taskId,epoch,turn.id,turn.id+':request:'+owner,{...raw,requestId:owner});
      } else {
        const state=raw.outcome==='unknown' || (raw.outcome==='succeeded' && !this.db.prepare("SELECT 1 FROM runtime_event WHERE task=? AND turn=? AND json_extract(data,'$.kind')='input'").get(taskId,turn.id))?'unknown':'settled';
        const outcome=state==='unknown'?'unknown':raw.outcome;
        const {recovered,...receipt}=raw;
        const settled=outcome===raw.outcome?receipt:{...receipt,outcome,detail:'Completion did not include an exact native input receipt'};
        if (!this.event(taskId,epoch,turn.id,turn.id+':settled:'+outcome,settled)) return;
        this.db.prepare('UPDATE runtime_turn SET state=?,outcome=? WHERE id=?').run(state,outcome,turn.id);
        if (state==='settled') this.db.prepare("UPDATE runtime_request SET state='closed' WHERE turn=? AND state='open'").run(turn.id);
      }
    });
    if (raw.kind==='settled') {
      for (const wake of [...(this.settledWaiters.get(taskId) ?? [])]) wake();
      const t=this.task(taskId);
      if(raw.outcome==='unknown' && t.epoch===epoch)this.scheduleRecovery(taskId);
      if(t.runtime==='claude' && t.epoch===epoch && this.claudeReceipts){
        if(raw.outcome!=='unknown' && t.session) try{dropClaudeReceipt(this.claudeReceipts,t.session,claudeInputId(raw.turnId));}catch{/* committed SQLite remains authoritative */}
      }
      this.scheduleSelection(taskId);
    }
  }
  private scheduleRecovery(id:string) {
    if(this.closed||!this.claudeReceipts||this.recoveryTimers.has(id))return;
    const turn=this.inFlight(id);if(!turn)return;
    const turnId=String(turn.id),task=this.task(id);
    if(task.runtime==='codex' && (!task.session || !this.db.prepare(
      "SELECT 1 FROM runtime_event WHERE task=? AND turn=? AND json_extract(data,'$.nativeTurnId') IS NOT NULL"
    ).get(id,turnId)))return;
    if(turn.state!=='unknown' && this.live.get(id)?.connection.isConnected?.()===true)return;
    const attempt=this.recoveryAttempts.get(id)??0;
    const delays=[task.runtime==='claude'?25:350,700,1000,3000,7000,10000,15000];
    if(attempt>=delays.length)return;
    const timer=setTimeout(()=>{
      this.recoveryTimers.delete(id);
      if(this.closed||this.inFlight(id)?.id!==turnId)return;
      if(this.busy.has(id)){this.scheduleRecovery(id);return;}
      this.recoveryAttempts.set(id,attempt+1);
      void this.reconcile(id,turnId).then(result=>{
        if(result==='unknown')this.scheduleRecovery(id);
        else this.recoveryAttempts.delete(id);
      }).catch(()=>this.scheduleRecovery(id));
    },delays[attempt]).unref();
    this.recoveryTimers.set(id,timer);
  }
  private async connectionFor(task: Task): Promise<NativeConnection> {
    let handle=this.live.get(task.id);
    if (handle?.connection.isConnected?.()===false) {
      // A dead transport is not a new turn. Close the old writer before
      // re-opening the exact session so reconcile can read, never re-submit.
      await handle.connection.close();
      this.live.delete(task.id);
      handle=undefined;
    }
    if (!handle) {
      const program=this.programs[task.runtime];
      let newClaudeSessionId:string|undefined;
      if (task.runtime==='claude' && this.claudeReceipts && !task.session) {
        const session=randomUUID();
        this.db.prepare('INSERT OR IGNORE INTO runtime_claude_session_intent(task,epoch,session) VALUES(?,?,?)').run(task.id,task.epoch,session);
        newClaudeSessionId=String(this.db.prepare('SELECT session FROM runtime_claude_session_intent WHERE task=? AND epoch=?').get(task.id,task.epoch)?.session);
      }
      const connection=await this.openers[task.runtime]({...program,cwd:task.cwd,
        ...(task.readOnly ? {readOnly:true} : {}),
        ...(task.permissionMode ? {permissionMode:task.permissionMode} : {}),
        ...(task.runtime==='claude'&&this.claudeReceipts ? {claudeReceiptDir:this.claudeReceipts,newClaudeSessionId} : {}),
        ...(task.model ? {model:task.model} : {}), ...(task.session ? {nativeSessionId:task.session} : {})},
        event=>this.accept(task.id,task.epoch,event));
      this.live.set(task.id,handle={epoch:task.epoch,connection});
    }
    if (handle.epoch!==task.epoch) throw new Error('native_stale_process');
    return handle.connection;
  }
  /** Read back an exact already-admitted native turn; never submit it again. */
  async reconcile(id: string, turnId: string) {
    return this.exclusive(id,async ()=>{
      const task=this.task(id);
      const turn=this.db.prepare('SELECT * FROM runtime_turn WHERE id=? AND task=? AND epoch=?')
        .get(turnId,id,task.epoch) as Turn | undefined;
      if (!turn) throw new Error('native_turn_identity_unknown');
      if (turn.state==='settled') return turn.outcome;
      const input=this.db.prepare("SELECT data FROM runtime_event WHERE task=? AND turn=? AND json_extract(data,'$.kind')='input'")
        .get(id,turnId);
      const exact=input && (JSON.parse(String(input.data)) as {nativeTurnId?:string}).nativeTurnId;
      if(task.runtime==='claude' && this.claudeReceipts){
        // The relay writes only the matching session's exact terminal result.
        // A partial assistant transcript is not completion proof.
        const uuid=exact??claudeInputId(turnId);
        const session=task.session??this.db.prepare('SELECT session FROM runtime_claude_session_intent WHERE task=? AND epoch=?')
          .get(task.id,task.epoch)?.session;
        if(typeof session!=='string') return 'unknown';
        const receipt=readClaudeReceipt(this.claudeReceipts,session,uuid);
        if(!receipt)return 'unknown';
        const old=this.live.get(id);
        if(old?.connection.isConnected?.()===false) {
          await old.connection.close();
          this.live.delete(id);
        }
        if(!task.session)this.accept(id,task.epoch,{kind:'session',sessionId:session});
        this.accept(id,task.epoch,{kind:'settled',turnId,outcome:receipt.outcome,recovered:{nativeTurnId:uuid,text:receipt.text}});
        return receipt.outcome;
      }
      if (!exact || !task.session) throw new Error('native_turn_identity_unknown');
      const h=await this.connectionFor(task);
      if (!h.lookup) return 'unknown';
      const observed=await h.lookup({id:turnId,nativeTurnId:exact});
      const outcome=typeof observed==='string'?observed:observed.outcome;
      this.accept(id,task.epoch,{kind:'settled',turnId,outcome,...(typeof observed==='string'?{}:
        {recovered:{nativeTurnId:exact,text:observed.text}})});
      return outcome;
    });
  }
  async submit(id: string, turnId: string, input: string, expectedEpoch: number) {
    return this.exclusive(id, async () => {
      if (!idOk(turnId) || !input.trim() || input.length>500_000) throw new Error('invalid_native_turn');
      const existing=this.db.prepare('SELECT * FROM runtime_turn WHERE id=?').get(turnId) as Turn | undefined;
      if (existing) {
        if (existing.task!==id || existing.body!==input || existing.epoch!==expectedEpoch) throw new Error('native_turn_id_conflict');
        return {replayed:true};
      }
      if (this.db.prepare('SELECT 1 FROM runtime_followup WHERE id=?').get(turnId)) throw new Error('native_followup_id_conflict');
      if (this.followupHead(id)) throw new Error('native_followup_queue_pending');
      await this.applySelection(id);
      return this.deliver(id,turnId,input,expectedEpoch);
    });
  }
  /** Rules out a turn that has not arrived: a submit still on its way is refused before any process starts. */
  withdraw(turnId: string, instance: string): { withdrawn: boolean } {
    if (!idOk(turnId)) throw new Error('invalid_native_turn');
    return this.tx(() => {
      if (!this.db.prepare('SELECT 1 FROM runtime_meta WHERE instance=?').get(instance)) throw new Error('native_instance_changed');
      if (this.db.prepare('SELECT 1 FROM runtime_turn WHERE id=? UNION ALL SELECT 1 FROM runtime_followup WHERE id=?').get(turnId,turnId))
        return { withdrawn:false };
      this.db.prepare('INSERT OR IGNORE INTO runtime_withdrawn(turn) VALUES(?)').run(turnId);
      return { withdrawn:true };
    });
  }
  private async deliver(id:string,turnId:string,input:string,expectedEpoch?:number,followup?:Followup) {
    if(!this.inFlight(id))this.recoveryAttempts.delete(id);
    const task=this.tx(() => {
      const t=this.task(id);
      if (expectedEpoch!==undefined && t.epoch!==expectedEpoch) throw new Error('native_stale_selection');
      if (this.inFlight(id)) throw new Error('native_turn_unsettled');
      if (this.db.prepare('SELECT 1 FROM runtime_withdrawn WHERE turn=?').get(turnId)) throw new Error('native_turn_withdrawn');
      if (followup) {
        if (!this.followupScopeMatches(t,followup.scope)) throw new Error('native_followup_task_scope_changed');
        const changed=this.db.prepare("UPDATE runtime_followup SET state='dispatched',body='',revision=revision+1 WHERE id=? AND state='queued' AND revision=?")
          .run(turnId,followup.revision).changes;
        if (!changed) throw new Error('native_followup_changed');
      }
      this.db.prepare("INSERT INTO runtime_turn(id,task,epoch,body,model,state) VALUES(?,?,?,?,?,'submitted')")
        .run(turnId,id,t.epoch,input,t.model);
      this.event(id,t.epoch,turnId,turnId+':submitted',{kind:'submitted',turnId,runtime:t.runtime,model:t.model});
      return t;
    });
    try {
      const connection=await this.connectionFor(task);
      await connection.submit({id:turnId,text:this.context(task,input),model:task.model});
      return { replayed:false };
    } catch (error) {
      const detail=error instanceof Error && /^native_claude_auto_(unavailable|profile_conflict)$/.test(error.message)
        ? error.message : undefined;
      this.accept(id,task.epoch,{kind:'settled',turnId,outcome:detail?'failed':'unknown',detail});
      throw error;
    }
  }
  async answer(id: string, requestId: string, reply: NativeAnswer) {
    return this.exclusive(id,async ()=>{
      const t=this.task(id), handle=this.live.get(id);
      const r=this.db.prepare("SELECT * FROM runtime_request WHERE id=? AND task=? AND epoch=? AND state='open'").get(requestId,id,t.epoch);
      if (!r || !handle || handle.epoch!==t.epoch || handle.connection.isConnected?.()===false ||
          !this.db.prepare("SELECT 1 FROM runtime_turn WHERE id=? AND state='received'").get(String(r.turn)))
        throw new Error('native_request_not_current');
      if ((r.kind==='input')!==(reply.kind==='input')) throw new Error('native_request_kind_mismatch');
      if (reply.answers) {
        const questions=this.requestDetails(requestId).questions ?? [{prompt:''}];
        if (!Array.isArray(questions) || questions.length!==reply.answers.length ||
            reply.answers.some((a,i)=>!a.length || (a.length>1 && !questions[i]?.multi)))
          throw new Error('native_request_answer_shape_mismatch');
      }
      // Persist admission before writing to the native process. An uncertain answer isn't retried.
      const admitted=this.db.prepare("UPDATE runtime_request SET state='answering' WHERE id=? AND state='open'").run(requestId);
      if (!admitted.changes) throw new Error('native_request_already_answered');
      try {
        await handle.connection.answer(String(r.native_id),reply);
        this.db.prepare("UPDATE runtime_request SET state='answered' WHERE id=?").run(requestId);
      } catch (e) {
        this.db.prepare("UPDATE runtime_request SET state='unknown' WHERE id=?").run(requestId);
        throw e;
      }
    });
  }
  async interrupt(id: string, expected?: {epoch:number;turn:string}) {
    return this.exclusive(id, async ()=>{
      const t=this.task(id), handle=this.live.get(id);
      if (!handle || handle.epoch!==t.epoch || handle.connection.isConnected?.()===false) throw new Error('native_process_not_owned');
      const turn=this.inFlight(id);
      if (!turn || turn.state!=='received' ||
          (expected && (expected.epoch!==t.epoch || expected.turn!==turn.id))) throw new Error('native_turn_not_current');
      if (!this.event(id,t.epoch,String(turn.id),turn.id+':interrupt-requested',{kind:'interrupt_requested',turnId:turn.id}))
        throw new Error('native_interrupt_already_requested');
      await handle.connection.interrupt();
    });
  }
  private requestDetails(id:string): {detail?:string;questions?:Array<{prompt:string;secret?:boolean;options?:string[];multi?:boolean}>} {
    const row=this.db.prepare("SELECT e.data FROM runtime_request r JOIN runtime_event e ON e.task=r.task AND e.turn=r.turn AND e.dedup=r.task||':'||r.epoch||':'||r.turn||':request:'||r.id WHERE r.id=?").get(id);
    return row ? JSON.parse(String(row.data)) : {};
  }
  /** Blocks until a turn of this task settles after `after` (a `runtime_event` sequence) or `timeoutMs` passes; returns the newest such receipt. */
  async wait(id: string, after: number, timeoutMs: number) {
    this.task(id);
    const deadline=Date.now()+timeoutMs;
    for (;;) {
      if (this.closed || this.waitsReleased) return {settled:null};
      const row=this.db.prepare("SELECT sequence,turn FROM runtime_event WHERE task=? AND sequence>? AND json_extract(data,'$.kind')='settled' ORDER BY sequence DESC LIMIT 1").get(id,after);
      if (row) return {settled:{sequence:Number(row.sequence),turn:String(row.turn)}};
      const left=deadline-Date.now();
      if (left<=0) return {settled:null};
      // Single-threaded: no receipt can commit between the read above and registering here.
      await new Promise<void>(resolve=>{
        const waiters=this.settledWaiters.get(id) ?? new Set();
        this.settledWaiters.set(id,waiters);
        const wake=()=>{ clearTimeout(timer); waiters.delete(wake); if (!waiters.size) this.settledWaiters.delete(id); resolve(); };
        const timer=setTimeout(wake,left);
        waiters.add(wake);
      });
    }
  }
  /** Answers every open long-poll now and holds no new one, so a socket server can finish closing. */
  releaseWaits() {
    this.waitsReleased=true;
    for (const waiters of [...this.settledWaiters.values()]) for (const wake of [...waiters]) wake();
  }
  inspect(id: string, after=0) {
    const task=this.task(id);
    const pending=this.db.prepare("SELECT id,epoch,model,state,outcome FROM runtime_turn WHERE task=? AND state<>'settled' ORDER BY rowid").all(id);
    const events=this.db.prepare('SELECT sequence,epoch,data FROM runtime_event WHERE task=? AND sequence>? ORDER BY sequence LIMIT 250')
      .all(id,after).map(e=>({sequence:Number(e.sequence),epoch:Number(e.epoch),event:JSON.parse(String(e.data)) as unknown}));
    const turns=this.db.prepare('SELECT id,epoch,body,model,state,outcome FROM runtime_turn WHERE task=? ORDER BY rowid DESC LIMIT 10')
      .all(id).reverse().map(t=>({...t,body:String(t.body).slice(0,1800),response:this.responseTail(id,String(t.id),2800)}));
    const handle=this.live.get(id);
    const online=handle?.epoch===task.epoch && handle.connection.isConnected?.()!==false;
    const requests=this.db.prepare("SELECT r.id,r.kind,r.state,r.turn FROM runtime_request r JOIN runtime_turn t ON t.id=r.turn WHERE r.task=? AND r.epoch=? AND t.state IN ('received','unknown') AND r.state IN ('open','answering','unknown') ORDER BY r.rowid")
      .all(id,task.epoch).map(r=>{
        const {detail,questions}=this.requestDetails(String(r.id));
        return {id:r.id,kind:r.kind,state:r.state,turn:r.turn,detail,questions,
          actionable:online && r.state==='open' && pending.some(t=>t.id===r.turn && t.state==='received')};
      });
    const active=pending.find(t=>t.state==='received' && t.epoch===task.epoch);
    const stop=active && online ? {turn:active.id,requested:Boolean(this.db.prepare("SELECT 1 FROM runtime_event WHERE task=? AND turn=? AND json_extract(data,'$.kind')='interrupt_requested'").get(id,String(active.id)))} : null;
    const queue=this.db.prepare("SELECT id,body,revision FROM runtime_followup WHERE task=? AND state='queued' ORDER BY rowid").all(id);
    const queueBlock=this.followupBlock(id);
    return {task,pending,selection:this.queued(id)??null,events,turns,requests,stop,queue,queueBlock:queueBlock==='empty'?null:queueBlock,instance:String(this.db.prepare("SELECT instance FROM runtime_meta WHERE id=1").get()?.instance)};
  }
  async close() {
    if (this.busy.size) throw new Error('native_task_busy');
    for (const [id,h] of this.live) { await h.connection.close(); this.live.delete(id); }
    this.closed=true;
    this.releaseWaits();
    for(const timer of this.recoveryTimers.values())clearTimeout(timer);
    this.recoveryTimers.clear();
    this.db.close();
    if (this.lock) unlinkSync(this.lock);
  }
}
