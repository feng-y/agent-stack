import { waitForWriterExit } from './writer-exit.js';
import { identify } from './process.js';
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import type { NativeAnswer, NativeConnection, NativeEmit, NativeOpen, NativeTurn, NativeLookup } from "./contracts.js";

type Obj = Record<string, unknown>;
const object = (value: unknown): Obj =>
  value !== null && typeof value === "object" && !Array.isArray(value) ? value as Obj : {};
const string = (value: unknown): string | undefined => typeof value === "string" ? value : undefined;
type Id = number | string;
const isId = (value: unknown): value is Id => typeof value === "number" || typeof value === "string";
type Ask = { id: Id; method: string; params: Obj };
type Active = { request: NativeTurn; nativeId?: string; early: Obj[] };
type Outcome = "succeeded" | "failed" | "interrupted" | "unknown";
class NativeRejection extends Error {}

const commandApproval = "item/commandExecution/requestApproval";
const fileApproval = "item/fileChange/requestApproval";
const permissionApproval = "item/permissions/requestApproval";
const userInput = "item/tool/requestUserInput";

export async function openCodex(options: NativeOpen, emit: NativeEmit): Promise<NativeConnection> {
  const args = options.args ?? ["app-server", "--listen", "stdio://"];
  const restrictions = options.readOnly ? ["-c", "mcp_servers={}",
    ...["shell_tool", "unified_exec", "code_mode_host", "plugins", "remote_plugin", "apps", "browser_use",
      "hooks", "multi_agent", "image_generation", "goals"]
      .flatMap(feature => ["--disable", feature])] : [];
  const child = spawn(options.executable, [...args, ...restrictions], {
    cwd: options.cwd, env: options.env ?? process.env, stdio: ["pipe", "pipe", "ignore"]
  });
  if (child.pid) options.onSpawn?.([identify(child.pid)]);
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
  const pending = new Map<number, { resolve: (result: Obj) => void; reject: (error: Error) => void; timer: NodeJS.Timeout }>();
  const asks = new Map<string, Ask>();
  const submitted = new Set<string>();
  let seq = 0;
  let askSeq = 0;
  let closed = false;
  let active: Active | undefined;
  let threadId: string;

  const settle = (outcome: Outcome, detail?: string) => {
    if (!active) return;
    const { request } = active;
    active = undefined;
    asks.clear();
    emit({ kind: "settled", turnId: request.id, outcome, ...(detail ? { detail } : {}) });
  };
  const disconnect = () => {
    if (closed) return;
    closed = true;
    lines.close();
    for (const waiter of pending.values()) {
      clearTimeout(waiter.timer);
      waiter.reject(new Error("Codex App Server disconnected"));
    }
    pending.clear();
    settle("unknown", "Codex disconnected; native outcome is not confirmed");
  };
  child.once("error", disconnect);
  child.once("close", disconnect);
  child.stdin.on("error", disconnect);
  child.stdout.on("error", disconnect);
  const write = (message: Obj): Promise<void> => new Promise((resolve, reject) => {
    if (closed) return reject(new Error("Codex App Server is closed"));
    child.stdin.write(JSON.stringify(message) + "\n", (error) => error ? reject(error) : resolve());
  });
  const rpc = (method: string, params: Obj, onResult?: (result: Obj) => void): Promise<Obj> => {
    if (closed) return Promise.reject(new Error("Codex App Server is closed"));
    const id = ++seq;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error("Codex App Server did not acknowledge the request"));
      }, 30_000);
      pending.set(id, { timer,
        resolve(result) {
          try { onResult?.(result); resolve(result); } catch (error) { reject(error as Error); }
        }, reject
      });
      void write({ id, method, params }).catch((error: Error) => {
        clearTimeout(timer);
        pending.delete(id);
        reject(error);
      });
    });
  };
  const rejectRequest = (id: Id) => {
    void write({ id, error: { code: -32601, message: "Unsupported or unbound Codex request" } }).catch(disconnect);
  };
  const dispatch = (message: Obj) => {
    const params = object(message.params);
    const turn = object(params.turn);
    const method = string(message.method);
    const id = message.id;
    const nativeId = string(params.turnId) ?? string(turn.id);
    if (params.threadId !== threadId || !active || !nativeId) {
      if (isId(id)) rejectRequest(id);
      return;
    }
    if (!active.nativeId) {
      if (active.early.length >= 1024) {
        disconnect();
        child.kill();
      } else active.early.push(message);
      return;
    }
    if (nativeId !== active.nativeId) {
      if (isId(id)) rejectRequest(id);
      return;
    }
    if (isId(id)) {
      const approval = method === commandApproval || method === fileApproval || method === permissionApproval;
      if (options.readOnly || (!approval && method !== userInput)) { rejectRequest(id); return; }
      const requestId = "codex:" + (++askSeq);
      asks.set(requestId, { id, method: method!, params });
      const questions = params.questions;
      const one = Array.isArray(questions) && questions.length === 1 ? object(questions[0]) : undefined;
      const detail = approval ? method === permissionApproval ? "Codex requested additional permissions for this turn"
        : method === commandApproval ? "Codex requested approval to execute a command"
        : "Codex requested approval to change files"
        : one && !one.isSecret ? string(one.question)?.slice(0, 1000) : "Codex requested user input";
      const display=!approval && Array.isArray(questions) ? questions.map(q=>{
        const item=object(q);
        return {prompt:item.isSecret ? "Codex 请求保密输入" : (string(item.question)??"").slice(0,1000),
          ...(item.isSecret===true ? {secret:true}:{}),
          ...(!item.isSecret && Array.isArray(item.options) ? {options:item.options.map(option=>string(object(option).label)??"").filter(Boolean).slice(0,12)}:{})
        };
      }) : [];
      emit({ kind: "request", turnId: active.request.id, requestId, requestKind: approval ? "approval" : "input", detail,
        ...(display.length>1 || display.some(q=>q.secret||q.options?.length) ? {questions:display} : {}) });
    } else if (method === "item/agentMessage/delta" && typeof params.delta === "string") {
      emit({ kind: "text", turnId: active.request.id, text: params.delta });
    } else if (method === "turn/completed") {
      switch (turn.status) {
        case "completed": settle("succeeded"); break;
        case "failed": settle("failed", "Codex reported turn failure"); break;
        case "interrupted": settle("interrupted"); break;
        default: settle("unknown", "Unrecognized Codex turn completion status");
      }
    }
  };
  lines.on("line", (line) => {
    let message: Obj;
    try { message = object(JSON.parse(line)); } catch { disconnect(); child.kill(); return; }
    if (!message.method && typeof message.id === "number") {
      const waiter = pending.get(message.id);
      if (!waiter) return;
      clearTimeout(waiter.timer);
      pending.delete(message.id);
      if (message.error) waiter.reject(new NativeRejection("Codex rejected the native request"));
      else waiter.resolve(object(message.result));
    } else dispatch(message);
  });

  try {
    await rpc("initialize", { clientInfo: { name: "hoopoe", title: "Hoopoe", version: "0.1.0" } });
    await write({ method: "initialized" });
    const session = await rpc(options.nativeSessionId ? "thread/resume" : "thread/start", {
      cwd: options.cwd,
      ...(options.readOnly ? { sandbox: "read-only", approvalPolicy: "never" } : {}),
      ...(options.nativeSessionId ? { threadId: options.nativeSessionId } : options.model ? { model: options.model } : {})
    });
    if (options.readOnly) {
      const sandbox = object(session.sandbox);
      if (sandbox.type !== "readOnly" || sandbox.networkAccess !== false || session.approvalPolicy !== "never") {
        throw new Error("Codex did not confirm read-only Review permissions");
      }
    }
    const thread = object(session.thread);
    const resolved = string(thread.id);
    if (!resolved || (options.nativeSessionId && resolved !== options.nativeSessionId)) {
      throw new Error("Codex failed to bind the requested native session");
    }
    if (object(thread.status).type === "active") throw new Error("Codex session already has an active turn");
    threadId = resolved;
    emit({ kind: "session", sessionId: resolved, model: string(session.model) });
  } catch (error) {
    disconnect();
    child.kill();
    throw error;
  }

  return {
    async submit(request) {
      if (closed) throw new Error("Codex App Server is closed");
      if (active) throw new Error("A Codex turn is already active");
      if (submitted.has(request.id)) throw new Error("This Codex operation was already submitted");
      submitted.add(request.id);
      const current: Active = { request, early: [] };
      active = current;
      try {
        await rpc("turn/start", {
          threadId, input: [{ type: "text", text: request.text, text_elements: [] }],
          ...(request.effort ? { effort: request.effort } : {}),
          ...(request.model ? { model: request.model } : {})
        }, (result) => {
          const nativeId = string(object(result.turn).id);
          if (!nativeId || active !== current) throw new Error("Codex turn acceptance could not be verified");
          current.nativeId = nativeId;
          emit({ kind: "input", turnId: request.id, nativeTurnId: nativeId });
          for (const event of current.early) dispatch(event);
          current.early.length = 0;
        });
      } catch (error) {
        if (active === current) settle(error instanceof NativeRejection ? "failed" : "unknown",
          error instanceof NativeRejection ? "Codex rejected turn start" : "Codex turn start could not be confirmed");
        if (!(error instanceof NativeRejection)) { disconnect(); child.kill(); }
        throw error;
      }
    },
    async answer(requestId, answer: NativeAnswer) {
      const ask = asks.get(requestId);
      if (!ask) throw new Error("Codex request is no longer pending");
      let result: Obj;
      if (ask.method === userInput) {
        const questions = Array.isArray(ask.params.questions) ? ask.params.questions.map(q=>string(object(q).id)) : [];
        const values=answer.answers ?? (typeof answer.text==='string' ? [[answer.text]] : []);
        if (answer.kind !== "input" || !values.length || values.length!==questions.length ||
            new Set(questions).size!==questions.length || questions.some(q=>!q)) {
          throw new Error("Codex input requires answers to each distinct native question");
        }
        result = { answers: Object.fromEntries(questions.map((id,i)=>[id,{answers:values[i]}])) };
      } else {
        if (answer.kind === "input") throw new Error("Codex approval requires allow or deny");
        result = ask.method === permissionApproval
          ? { permissions: answer.kind === "allow" ? object(ask.params.permissions) : {}, scope: "turn" }
          : { decision: answer.kind === "allow" ? "accept" : "decline" };
      }
      // A broken pipe does not prove non-delivery. Never automatically send twice.
      asks.delete(requestId);
      await write({ id: ask.id, result }).catch((error) => { disconnect(); child.kill(); throw error; });
    },
    async interrupt() {
      const nativeId = active?.nativeId;
      if (!nativeId) throw new Error("No confirmed active Codex turn to interrupt");
      await rpc("turn/interrupt", { threadId, turnId: nativeId });
    },
    isConnected: () => !closed,
    async lookup({ nativeTurnId }: { id: string; nativeTurnId: string }): Promise<NativeLookup> {
      try {
        const result = await rpc("thread/read", { threadId, includeTurns: true });
        const thread = object(result.thread);
        if (thread.id !== threadId || !Array.isArray(thread.turns)) return "unknown";
        const exact = thread.turns.map(object).filter((turn) => turn.id === nativeTurnId);
        if (exact.length !== 1) return "unknown";
        switch (exact[0]?.status) {
          case "completed": {
            const items=exact[0]?.items;
            const text=Array.isArray(items)?items.map(object).filter(item=>item.type==='agentMessage'&&typeof item.text==='string')
              .map(item=>String(item.text)).join("\n").slice(-20000):"";
            return text ? {outcome:"succeeded",text} : "succeeded";
          }
          case "failed": return "failed";
          case "interrupted": return "interrupted";
          default: return "unknown";
        }
      } catch { return "unknown"; }
    },
    async close() {
      disconnect();
      await waitForWriterExit(child);
    }
  };
}
