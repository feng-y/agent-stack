import { obj, str, MAX_BODY } from './types.js';
import type { NativeEvent, Observation } from './types.js';

export function observations(events: NativeEvent[]): Observation {
  const calls = new Map(events.filter(r => r.kind === 'tool_call' && r.call_id).map(r => [r.call_id!, r]));
  const results = new Map(events.filter(r => r.kind === 'tool_result' && r.call_id).map(r => [r.call_id!, r]));
  const errors = events.filter(r => r.kind === 'tool_result' && r.is_error === true);
  const pending = [...calls].filter(([id, r]) => !results.has(id) && ['AskUserQuestion', 'request_user_input'].includes(r.tool ?? '')).map(([, r]) => r);
  const resources = new Set<string>(), artifacts = new Set<string>(), edited = new Set<string>();
  const tests: Observation['test_commands'] = [];
  for (const r of events) {
    if (r.kind === 'assistant') {
      for (const m of r.text.matchAll(/https?:\/\/[^\s<>"']+/g)) resources.add(m[0].replace(/[.,;:)\]}。，；：]+$/, ''));
      for (const m of r.text.matchAll(/(?:\/|~\/)[^\s<>"']+\.(?:md|html|pdf|json|png|svg)\b/g)) artifacts.add(m[0]);
    }
    if (r.kind !== 'tool_call') continue;
    let args = {};
    try { args = obj(JSON.parse(r.text)); } catch { /* tool arguments may be truncated */ }
    const a = obj(args), tool = r.tool ?? '', outcome = r.call_id ? results.get(r.call_id) : undefined;
    // Observed successful edit-tool result, not proof the current file still has the change.
    if (outcome && outcome.is_error === false) {
      if (['Edit', 'Write', 'MultiEdit', 'edit', 'write'].includes(tool)) {
        const name = str(a.file_path) ?? str(a.path);
        if (name) edited.add(name);
      }
      if (tool === 'apply_patch') for (const m of r.text.matchAll(/^\*\*\* (?:Update|Add|Delete) File: ([^\n]+)/gm)) if (m[1]) edited.add(m[1]);
    }
    if (!['Bash', 'bash', 'exec_command', 'shell', 'exec', 'local_shell'].includes(tool)) continue;
    const command = str(a.command) ?? str(a.cmd) ?? '';
    if (!/\b(?:pytest|unittest|cargo test|go test|npm (?:run )?test|pnpm (?:run )?test|ctest)\b/.test(command)) continue;
    const state = outcome?.is_error === true ? 'tool_error' :
      outcome?.is_error === false && !/[|;&\n]/.test(command) ? 'tool_returned_without_error' : 'unknown';
    tests.push({command: command.slice(0, MAX_BODY), state, call_id: r.call_id ?? null});
  }
  return {tool_calls: calls.size, tool_results: results.size, observed_errors: errors.slice(-5),
    observed_edit_paths: [...edited].sort().slice(0, 40), test_commands: tests.slice(-10),
    question_candidates: pending.slice(-5), resources: [...resources].sort().slice(0, 40),
    artifact_mentions: [...artifacts].sort().slice(0, 40),
    last_reply: events.findLast(r => r.kind === 'assistant') ?? null,
    scope: 'returned_event_window', verification: 'not_a_verdict'};
}
