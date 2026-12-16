import { createHash } from 'node:crypto';
import { checkDeferredQuestions, type DeferredAnswer, type DeferredOperation } from '../deferred.js';
import type { EffectAuthorization, EffectExecutor, EffectProbe, EffectRecord, EffectResult } from '../effects.js';
import type { RuntimeWait } from '../run.js';
import { scopeId, type Scope } from '../scope.js';

/**
 * One pending prompt of a native agent runtime, as the host's native port identified it.
 * `binding` names the runtime session; `request` is the port's id for this exact prompt and content.
 * A question has `tool` `question` and its `DeferredQuestion[]` as JSON in `command`.
 */
export type NativeRequest = { worker: string; binding: string; request: string; call: string; tool: string; command: string };
export type NativeDecision = 'allow_once' | 'deny';
/** What a native tool call ended as. Only `ran` and `rejected` say which decision the runtime acted on. */
export type NativeOutcome = 'ran' | 'rejected' | 'aborted' | 'unknown';
/**
 * The port's receipt. `refused` means the port proved no key reached the runtime. `deferred` means the host
 * paused admission before any key, so a live claim can return its spent decision for revocation or retry. `returned` means the
 * port submitted the decision; `outcome` is what the runtime then recorded for the bound call, if known.
 * `answerMatch` is true only when the runtime recorded exactly the answers that were sent.
 * A port throws when it cannot tell whether the decision reached the runtime.
 */
export type NativeReceipt =
  | { state: 'refused'; reason: string }
  | { state: 'deferred' }
  | { state: 'returned'; request: string; outcome: NativeOutcome | null; answerMatch?: boolean | null; detail?: unknown };

export type NativeLookupReceipt = Pick<Extract<NativeReceipt, { state: 'returned' }>, 'request' | 'outcome' | 'answerMatch'>;

export interface NativeInteractionPort {
  decide(request: NativeRequest, decision: NativeDecision): Promise<NativeReceipt>;
  answer(request: NativeRequest, answers: DeferredAnswer[]): Promise<NativeReceipt>;
  /** Read the original request receipt, without sending keys. A match is for the actual submitted answers. */
  receipt?(request: NativeRequest, scope: Scope): Promise<NativeLookupReceipt | null>;
  /** Legacy outcome-only recovery, usable for approval but not structured answers. */
  outcome?(request: NativeRequest): Promise<NativeOutcome | null>;
}

const fields = ['worker', 'binding', 'request', 'call', 'tool', 'command'] as const;
export const NATIVE_QUESTION = 'question';

/** The wait's operation for one native request; its digest binds the person's answer to this exact prompt. */
export function nativeOperation(request: NativeRequest): DeferredOperation {
  return { connector: 'native', name: 'permission', params: JSON.stringify(fields.map(key => request[key])) };
}

/** One wait per native prompt in a scope, so whoever reaches it first (the agent or the person) names the same wait. */
export function nativeWaitId(scope: Scope, request: NativeRequest): string {
  const hex = createHash('sha256').update(JSON.stringify([scopeId(scope), request.worker, request.binding, request.request])).digest('hex');
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20, 32)].join('-');
}

export function nativeRequestOf(operation: DeferredOperation): NativeRequest {
  const values: unknown = operation.connector === 'native' && operation.name === 'permission' ? JSON.parse(operation.params) : null;
  if (!Array.isArray(values) || values.length !== fields.length || !values.every(value => typeof value === 'string' && value)) {
    throw new Error('not a native permission operation');
  }
  return Object.fromEntries(fields.map((key, index) => [key, values[index]])) as NativeRequest;
}

/** The wait a native prompt opens: an approval for a tool call, a structured input wait for a question. Throws on questions a wait cannot hold. */
export function nativeWait(scope: Scope, request: NativeRequest, delivery: string): RuntimeWait {
  const base = { waitId: nativeWaitId(scope, request), operation: nativeOperation(request), delivery: { kind: delivery, target: request.worker } };
  if (request.tool !== NATIVE_QUESTION) {
    return { ...base, kind: 'approval', question: `${request.worker} asks to run ${request.tool}: ${request.command}` };
  }
  const questions: unknown = JSON.parse(request.command);
  checkDeferredQuestions(questions);
  return { ...base, kind: 'input', questions, question: `${request.worker} asks: ${questions.map(item => item.text).join(' / ')}` };
}

const expected: Record<NativeDecision, NativeOutcome> = { allow_once: 'ran', deny: 'rejected' };

/**
 * Executes the delivery Effect of a native wait. It confirms only when the runtime recorded the outcome
 * the decision implies, or exactly the answers sent, for this request; fails only on a port-proven refusal
 * before any key; and otherwise throws so the Effect stays unknown and is never sent again.
 */
export function nativeDecisionExecutor(port: NativeInteractionPort,
  authorize: (effect: EffectRecord) => Promise<EffectAuthorization> | EffectAuthorization = () => 'allow'): EffectExecutor {
  const plan = (effect: EffectRecord) => {
    if (!effect.wait) throw new Error('native decision without a wait');
    const request = nativeRequestOf(effect.wait.operation);
    if (effect.wait.decision === 'answer') {
      if (!effect.wait.answers) throw new Error('native answer without answers');
      return { request, answers: effect.wait.answers };
    }
    return { request, decision: effect.wait.decision === 'approve' ? 'allow_once' as const : 'deny' as const };
  };
  return {
    idempotent: false,
    authorize,
    async execute(effect): Promise<EffectResult> {
      const step = plan(effect);
      const receipt = 'answers' in step ? await port.answer(step.request, step.answers) : await port.decide(step.request, step.decision);
      if (receipt.state === 'deferred') return { status: 'deferred' };
      if (receipt.state === 'refused') return { status: 'failed', retryable: false, error: 'native_refused:' + receipt.reason };
      const proven = 'answers' in step ? receipt.answerMatch === true : receipt.outcome === expected[step.decision];
      if (receipt.request === step.request.request && proven) {
        return { status: 'confirmed', receipt: { request: receipt.request, ...('answers' in step ? { answers: step.answers } : { decision: step.decision }), outcome: receipt.outcome } };
      }
      throw new Error('native decision not proven: outcome ' + (receipt.outcome ?? 'none'));
    },
    async status(effect): Promise<EffectProbe> {
      const step = plan(effect);
      if (port.receipt) {
        const receipt = await port.receipt(step.request, effect.scope);
        if (receipt?.request !== step.request.request) return { status: 'unknown' };
        if ('answers' in step) {
          return receipt.answerMatch === true && receipt.outcome === 'ran'
            ? { status: 'confirmed', receipt: { request: receipt.request, outcome: 'ran', answerMatch: true, settled: 'native receipt' } }
            : { status: 'unknown' };
        }
        return receipt.outcome === expected[step.decision]
          ? { status: 'confirmed', receipt: { request: receipt.request, decision: step.decision, outcome: receipt.outcome, settled: 'native receipt' } }
          : { status: 'unknown' };
      }
      if ('answers' in step) return { status: 'unknown' };
      const outcome = port.outcome ? await port.outcome(step.request) : null;
      return outcome === expected[step.decision]
        ? { status: 'confirmed', receipt: { request: step.request.request, decision: step.decision, outcome, settled: 'native outcome' } }
        : { status: 'unknown' };
    },
  };
}
