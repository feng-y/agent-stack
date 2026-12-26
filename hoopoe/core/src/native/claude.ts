import { waitForWriterExit } from './writer-exit.js';
import { identify } from './process.js';
import { fileURLToPath } from "node:url";
import { claudeInputId } from "./claude-receipt.js";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { createInterface } from "node:readline";
import type { NativeAnswer, NativeConnection, NativeEmit, NativeOpen, NativeTurn } from "./contracts.js";

type Json = Record<string, unknown>;
function object(value: unknown): Json {
  return value && typeof value === "object" && !Array.isArray(value) ? value as Json : {};
}
const string = (value: unknown) => typeof value === "string" ? value : undefined;

export async function openClaude(options: NativeOpen, emit: NativeEmit): Promise<NativeConnection> {
  const sessionId = options.nativeSessionId ?? options.newClaudeSessionId ?? randomUUID();
  if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(sessionId))
    throw new Error("Claude Code requires an exact native session UUID");
  const args = options.args ?? [];
  const provided = (flag: string) => args.some((arg) => arg === flag || arg.startsWith(flag + "="));
  const auto = options.permissionMode === "auto";
  if (auto && (["--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--permission-prompt-tool", "--add-dir"].some(provided) ||
      args.some((arg, i) => (arg === "--permission-mode" && args[i+1] !== "auto") ||
        (arg.startsWith("--permission-mode=") && arg !== "--permission-mode=auto") ||
        (arg === "--permission-prompts" && args[i+1] !== "none") ||
        (arg.startsWith("--permission-prompts=") && arg !== "--permission-prompts=none"))))
    throw new Error("native_claude_auto_profile_conflict");
  if (["--resume", "-r", "--continue", "-c", "--session-id", "--fork-session", "--no-session-persistence"].some(provided))
    throw new Error("Claude Code profile cannot override the task session binding");
  if (options.readOnly && ["--tools", "--allowedTools", "--allowed-tools", "--mcp-config", "--setting-sources",
    "--settings", "--plugin-dir", "--permission-prompt-tool", "--dangerously-skip-permissions"].some(provided))
    throw new Error("Claude Code profile cannot override read-only Review permissions");
  const launch = [
    ...args,
    ...(options.readOnly ? ["--tools", "Read,Grep,Glob", "--strict-mcp-config", "--disallowedTools", "mcp__*",
      "--setting-sources", ""] : []),
    "-p", "--verbose", "--input-format", "stream-json", "--output-format", "stream-json",
    "--replay-user-messages",
    ...(auto ? [
      ...(provided("--permission-mode") ? [] : ["--permission-mode", "auto"]),
      ...(provided("--permission-prompts") ? [] : ["--permission-prompts", "none"]),
    ] : provided("--permission-prompt-tool") ? [] : ["--permission-prompt-tool", "stdio"]),
    ...(options.nativeSessionId ? ["--resume", sessionId] : ["--session-id", sessionId]),
    ...(options.model ? ["--model", options.model] : []),
  ];
  const relay = options.claudeReceiptDir;
  const child = spawn(relay ? process.execPath : options.executable,
    relay ? [fileURLToPath(new URL('./claude-relay.js',import.meta.url)),relay,sessionId,auto?"auto":"",options.executable,...launch] : launch,
    { cwd: options.cwd, env: options.env ?? process.env, stdio: ["pipe", "pipe", "ignore"], shell: false }); // Native stderr may contain sensitive local configuration.
  const processes = child.pid ? [identify(child.pid)] : [];
  if (child.pid) options.onSpawn?.([...processes]);
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
  type Pending = { ok: (response: Json) => void; fail: (error: Error) => void; timer: NodeJS.Timeout };
  const controls = new Map<string, Pending>();
  const approvals = new Map<string, { input: Json; kind: "approval" | "input"; questions: string[] }>();
  const seenRequests = new Set<string>();
  let active: { turn: NativeTurn; uuid: string; acknowledged: boolean; interrupted: boolean } | undefined;
  let busy = false;
  let interruptPending = false;
  let dead = false;
  let model = options.model;
  let override = options.model;
  let sessionConfirmed = false;

  function settle(outcome: "succeeded" | "failed" | "interrupted" | "unknown", detail?: string) {
    if (!active) return;
    const turnId = active.turn.id;
    active = undefined;
    approvals.clear();
    emit({ kind: "settled", turnId, outcome, ...(detail ? { detail } : {}) });
  }
  function stop(reason: string) {
    if (dead) return;
    dead = true;
    for (const pending of controls.values()) {
      clearTimeout(pending.timer);
      pending.fail(new Error(reason));
    }
    controls.clear();
    lines.close();
    child.kill();
    settle("unknown", reason);
  }
  child.once("error", () => stop("Claude Code could not start or disconnected"));
  child.stdin.on("error", () => stop("Claude Code input channel disconnected"));
  child.stdout.on("error", () => stop("Claude Code output channel disconnected"));
  child.once("close", () => stop("Claude Code exited without a native result"));

  function write(message: Json): Promise<void> {
    if (dead || !child.stdin.writable) return Promise.reject(new Error("Claude Code connection is closed"));
    return new Promise((resolve, reject) => {
      child.stdin.write(JSON.stringify(message) + "\n", (error) => {
        if (!error) return resolve();
        stop("Claude Code write failed; delivery is unknown");
        reject(new Error("Claude Code write failed; delivery is unknown"));
      });
    });
  }
  function control(request: Json): Promise<Json> {
    if (dead) return Promise.reject(new Error("Claude Code connection is closed"));
    const id = randomUUID();
    return new Promise((ok, fail) => {
      const timer = setTimeout(() => stop("Claude Code did not acknowledge a control request"), 10_000);
      controls.set(id, { ok, fail, timer });
      void write({ type: "control_request", request_id: id, request }).catch(() =>
        stop("Claude Code control request delivery is unknown"));
    });
  }
  function acknowledge() {
    if (!active || active.acknowledged) return;
    active.acknowledged = true;
    emit({ kind: "input", turnId: active.turn.id, nativeTurnId: active.uuid });
  }

  lines.on("line", (line) => {
    if (dead || !line.trim()) return;
    let packet: Json;
    try { packet = object(JSON.parse(line)); } catch {
      stop("Claude Code emitted invalid stream-json");
      return;
    }
    if (relay && processes.length === 1 && packet.type === "claude_process" && typeof packet.pid === "number") {
      processes.push(identify(packet.pid));
      options.onSpawn?.([...processes]);
      return;
    }
    if (packet.type === "control_response") {
      const response = object(packet.response);
      const id = string(response.request_id);
      const pending = id ? controls.get(id) : undefined;
      if (!pending || !id) return;
      controls.delete(id);
      clearTimeout(pending.timer);
      if (response.subtype === "success") pending.ok(object(response.response));
      else pending.fail(new Error("Claude Code rejected a control request"));
      return;
    }
    if (packet.type === "control_cancel_request") {
      const id = string(packet.request_id);
      if (id) approvals.delete(id);
      return;
    }
    if (packet.type === "control_request") {
      const request = object(packet.request);
      const id = string(packet.request_id);
      if (!active || !sessionConfirmed || !id || request.subtype !== "can_use_tool") {
        stop("Claude Code sent an unexpected native control request");
        return;
      }
      if (options.readOnly || auto) {
        stop(auto ? "Claude Code requested approval in non-interactive auto mode" :
          "Claude Code requested a tool approval during read-only Review");
        return;
      }
      if (seenRequests.has(id)) return;
      seenRequests.add(id);
      acknowledge();
      const input = object(request.input);
      const tool = string(request.tool_name);
      const kind = tool === "AskUserQuestion" ? "input" : "approval";
      const definitions = kind === "input" && Array.isArray(input.questions) ? input.questions.map(object) : [];
      const questions = definitions.map(value => string(value.question) ?? "");
      const display = definitions.map((value,index) => ({
        prompt:questions[index]!.slice(0,1000),
        ...(value.multiSelect===true ? {multi:true}:{}),
        ...(Array.isArray(value.options) ? {options:value.options.map(option=>string(object(option).label)??"").filter(Boolean).slice(0,12)} : {})
      }));
      approvals.set(id, { input, kind, questions });
      emit({ kind: "request", turnId: active.turn.id, requestId: id, requestKind: kind,
        detail: kind === "input" && questions.length ? questions.join("\n").slice(0,3000) : tool ?? "Claude Code tool approval",
        ...(display.length ? {questions:display} : {}) });
      return;
    }
    const observedId = string(packet.session_id);
    if (observedId && observedId !== sessionId) {
      stop("Claude Code returned a different native session");
      return;
    }
    if (packet.type === "system" && packet.subtype === "init" && observedId) {
      if (auto && packet.permissionMode !== "auto") {
        stop("Claude Code did not retain native auto mode at session initialization");
        return;
      }
      sessionConfirmed = true;
      model = string(packet.model) ?? model;
      emit({ kind: "session", sessionId, ...(model ? { model } : {}), ...(auto ? {permissionMode:"auto"} : {}) });
      return;
    }
    if (!active) return;
    if (packet.type === "result" && observedId && !sessionConfirmed) {
      // Initialization failure is not a confirmed turn: don't claim input receipt.
      stop("Claude Code did not confirm native session initialization");
      return;
    }
    if (!sessionConfirmed || !observedId) return;
    if (packet.type === "user" && packet.uuid === active.uuid) acknowledge();
    if (packet.type === "result") {
      acknowledge();
      const text = string(packet.result);
      if (packet.subtype === "success" && packet.is_error !== true) {
        if (text) emit({ kind: "text", turnId: active.turn.id, text });
        settle(active.interrupted ? "interrupted" : "succeeded");
      } else {
        settle(active.interrupted ? "interrupted" : "failed", "Claude Code reported a native turn error");
      }
    }
  });

  try {
    const initialized = await control({ subtype: "initialize" });
    if (auto && initialized.current_permission_mode !== "auto")
      throw new Error("Claude Code did not confirm auto mode before input");
  } catch (error) {
    stop("Claude Code stream initialization failed");
    if (auto) throw new Error("native_claude_auto_unavailable");
    throw error;
  }

  return {
    async submit(turn) {
      if (dead) throw new Error("Claude Code connection is closed");
      if (active || busy) throw new Error("Claude Code has an unfinished turn");
      busy = true;
      try {
        if (turn.model !== undefined && (turn.model ?? undefined) !== override) {
          // The stream control request expects a string; "default" clears the override.
          await control({ subtype: "set_model", model: turn.model ?? "default" });
          override = turn.model ?? undefined;
          model = override;
          if (sessionConfirmed) emit({ kind: "session", sessionId, ...(model ? { model } : {}) });
        }
        const uuid = relay ? claudeInputId(turn.id) : randomUUID();
        active = { turn, uuid, acknowledged: false, interrupted: false };
        await write({ type: "user", uuid, session_id: sessionId, parent_tool_use_id: null,
          message: { role: "user", content: [{ type: "text", text: turn.text }] } });
      } catch (error) {
        if (active) stop("Claude Code turn delivery is unknown");
        throw error;
      } finally { busy = false; }
    },
    async answer(id, answer: NativeAnswer) {
      const request = approvals.get(id);
      if (!request || !active || dead) throw new Error("Claude Code request is not pending");
      let response: Json;
      if (answer.kind === "deny") {
        response = { behavior: "deny", message: "Denied by the user" };
      } else if (request.kind === "input") {
        const values=answer.answers ?? (answer.text ? [[answer.text]] : []);
        if (answer.kind !== "input" || !values.length || values.length!==request.questions.length ||
            new Set(request.questions).size!==request.questions.length || request.questions.some(q=>!q))
          throw new Error("Claude Code requires answers to each distinct native question");
        response = { behavior: "allow", updatedInput: {
          ...request.input, answers: Object.fromEntries(request.questions.map((question,i)=>[question,values[i]!.join(", ")])),
        } };
      } else {
        if (answer.kind !== "allow") throw new Error("Claude Code requires an approval decision");
        response = { behavior: "allow", updatedInput: request.input };
      }
      approvals.delete(id); // Never replay even if the delivery acknowledgement is lost.
      await write({ type: "control_response", response: { subtype: "success", request_id: id, response } });
    },
    async interrupt() {
      if (!active || active.interrupted || interruptPending || dead)
        throw new Error("No interruptible Claude Code turn");
      const turn = active;
      interruptPending = true;
      try {
        await control({ subtype: "interrupt" });
        turn.interrupted = true;
      } finally { interruptPending = false; }
    },
    isConnected: () => !dead,
    async close() { stop("Claude Code connection closed before a native result"); await waitForWriterExit(child); },
  };
}
