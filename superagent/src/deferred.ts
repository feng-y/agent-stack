import { createHash } from 'node:crypto';
import { SuperAgentError } from './errors.js';
import type { DocumentStore, TransactionContext } from './ports.js';

/** A controlled operation parked for a human decision. The operation and its digest are immutable; the answer binds to them. */
export type DeferredOperation = { connector: string; name: string; params: string; args?: readonly string[] };
export type DeferredKind = 'input' | 'approval';
/** One stable choice on a structured Ask. The id never changes for this wait; `recommended` is only a hint. */
export type DeferredAskOption = { id: string; label: string; description?: string; recommended?: boolean };
/** Where the question really came from. A Task is recorded only when the source message carried one. */
export type DeferredAskSource = { runId?: string; taskId?: number; botId?: string };
/** One question of a structured Ask. A pick is an index into `options`; `allowOther` admits the person's own text. */
export type DeferredQuestion = { id: string; header: string; text: string; options: string[]; multiSelect: boolean; allowOther: boolean };
export type DeferredAnswer = { questionId: string; picks: number[]; other?: string };
/** The structured form of an input wait. It adds presentation, never an execution grant. */
export type DeferredAsk = { title?: string; options?: DeferredAskOption[]; questions?: DeferredQuestion[]; source?: DeferredAskSource };
export type DeferredState = 'open' | 'answered' | 'approved' | 'denied' | 'consumed' | 'invalidated';
/**
 * The Effect that delivers the person's answer: approve, deny or a structured answer becomes one
 * Effect of this kind and target, recorded with the answer. Used when the answer itself is the
 * external action, such as answering a native runtime's permission prompt or question.
 */
export type DeferredDelivery = { kind: string; target: string };
export type DeferredDecision = 'approve' | 'deny' | 'answer';
export type DeferredAdmission = { decision: DeferredDecision; alreadySpent?: true;
  /** Restores the exact revision this admission spent, inside its live Effect settlement. */
  release?: (db: TransactionContext) => Promise<void> };
export type DeferredChoice = { optionId?: string; answers?: DeferredAnswer[] };
export type DeferredRequest = {
  waitId: string; workRef: string; sourceRunId: string; kind: DeferredKind; recipientRole: string;
  question: string; targetRevision: number; grantRef?: string; createdAt: number; state: DeferredState;
  operation?: DeferredOperation; operationDigest?: string;
  sourceRequestId?: string;
  /** The native session that asked; a later answer continues it. */
  sourceSessionId?: string;
  /** Structured Ask fields for an input wait; absent on text waits saved before this field existed. */
  ask?: DeferredAsk;
  delivery?: DeferredDelivery;
  answerText?: string; answerDigest?: string; answerOptionId?: string; answers?: DeferredAnswer[]; answerEventId?: number; answerMessageId?: string; invalidated?: string;
};
/** A caller's full binding: the owner plus the workRef prefix of the exact scope it may touch. */
export type DeferredRef = { owner: string; workRefPrefix: string };
const inScope = (ref: DeferredRef, request: DeferredRequest) =>
  request.workRef === ref.workRefPrefix || request.workRef.startsWith(ref.workRefPrefix + ':');
export type DeferredOpen = {
  waitId: string; workRef: string; sourceRunId: string; kind: DeferredKind; recipientRole: string;
  question: string; targetRevision: number; grantRef?: string; operation?: DeferredOperation; operationDigest?: string;
  sourceRequestId?: string; sourceSessionId?: string; ask?: DeferredAsk; delivery?: DeferredDelivery;
};

const scope = 'deferred-request';
const indexScope = 'deferred-index';
const digest = (value: string) => createHash('sha256').update(value).digest('hex');
const immutable = (request: DeferredRequest) => JSON.stringify([request.workRef, request.sourceRunId, request.kind,
  request.recipientRole, request.question, request.targetRevision, request.grantRef ?? null, request.operationDigest ?? null, request.sourceRequestId ?? null, request.sourceSessionId ?? null,
  request.ask ?? null, request.delivery ?? null]);

const askOptionId = /^[a-z0-9][a-z0-9_-]{0,31}$/;
/** Validates and normalizes the model's optional choices; missing ids become opt1..optN for this wait. */
export function parseAskOptions(value: unknown): DeferredAskOption[] | undefined {
  if (value === undefined || value === null) return undefined;
  if (!Array.isArray(value) || !value.length || value.length > 6) throw new SuperAgentError(400, 'invalid_deferred_request');
  const seen = new Set<string>();
  return value.map((raw, index) => {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new SuperAgentError(400, 'invalid_deferred_request');
    const item = raw as Record<string, unknown>;
    if (typeof item.label !== 'string' || !item.label.trim() || item.label.length > 200 ||
      item.description !== undefined && (typeof item.description !== 'string' || item.description.length > 500) ||
      item.recommended !== undefined && typeof item.recommended !== 'boolean') throw new SuperAgentError(400, 'invalid_deferred_request');
    const id = item.id === undefined ? 'opt' + (index + 1) : item.id;
    if (typeof id !== 'string' || !askOptionId.test(id) || seen.has(id)) throw new SuperAgentError(400, 'invalid_deferred_request');
    seen.add(id);
    return { id, label: item.label.trim(), ...(item.description ? { description: item.description } : {}),
      ...(item.recommended === true ? { recommended: true as const } : {}) };
  });
}

export function parseAskTitle(value: unknown): string | undefined {
  if (value === undefined || value === null || value === '') return undefined;
  if (typeof value !== 'string' || !value.trim() || value.trim().length > 200) throw new SuperAgentError(400, 'invalid_deferred_request');
  return value.trim();
}

export function checkDeferredQuestions(questions: unknown): asserts questions is DeferredQuestion[] {
  if (!Array.isArray(questions) || !questions.length || questions.length > 10 ||
    new Set(questions.map(question => question?.id)).size !== questions.length ||
    questions.some(question => !question || typeof question !== 'object' || typeof question.id !== 'string' || !askOptionId.test(question.id) ||
      typeof question.header !== 'string' || question.header.length > 200 ||
      typeof question.text !== 'string' || !question.text || question.text.length > 2000 ||
      !Array.isArray(question.options) || !question.options.length || question.options.length > 8 ||
      question.options.some((option: unknown) => typeof option !== 'string' || !option || option.length > 200) ||
      typeof question.multiSelect !== 'boolean' || typeof question.allowOther !== 'boolean')) throw new SuperAgentError(400, 'invalid_deferred_request');
}

function checkAsk(ask: DeferredAsk, kind: DeferredKind) {
  if (kind !== 'input') throw new SuperAgentError(400, 'invalid_deferred_request');
  if (ask.title !== undefined && (typeof ask.title !== 'string' || !ask.title || ask.title.length > 200)) throw new SuperAgentError(400, 'invalid_deferred_request');
  if (ask.options !== undefined && (!Array.isArray(ask.options) || !ask.options.length || ask.options.length > 6 ||
    new Set(ask.options.map(option => option.id)).size !== ask.options.length || ask.options.some(option =>
      !askOptionId.test(option.id) || typeof option.label !== 'string' || !option.label || option.label.length > 200 ||
      option.description !== undefined && (typeof option.description !== 'string' || option.description.length > 500) ||
      option.recommended !== undefined && typeof option.recommended !== 'boolean'))) throw new SuperAgentError(400, 'invalid_deferred_request');
  if (ask.questions !== undefined && ask.options !== undefined) throw new SuperAgentError(400, 'invalid_deferred_request');
  if (ask.questions !== undefined) checkDeferredQuestions(ask.questions);
  if (ask.source !== undefined && (!ask.source || typeof ask.source !== 'object' ||
    ask.source.runId !== undefined && typeof ask.source.runId !== 'string' ||
    ask.source.taskId !== undefined && !Number.isSafeInteger(ask.source.taskId) ||
    ask.source.botId !== undefined && typeof ask.source.botId !== 'string')) throw new SuperAgentError(400, 'invalid_deferred_request');
}

/** Every question answered exactly once with a choice it allows. */
function checkAnswers(questions: DeferredQuestion[], answers: unknown): asserts answers is DeferredAnswer[] {
  if (!Array.isArray(answers) || answers.length !== questions.length) throw new SuperAgentError(400, 'invalid_deferred_answer');
  const ids = new Set<string>();
  for (const answer of answers) {
    const question = answer && typeof answer === 'object' ? questions.find(item => item.id === answer.questionId) : undefined;
    if (!question || ids.has(question.id) || Object.keys(answer).some(key => !['questionId', 'picks', 'other'].includes(key))) {
      throw new SuperAgentError(400, 'invalid_deferred_answer');
    }
    ids.add(question.id);
    const { picks, other } = answer;
    if (!Array.isArray(picks) || new Set(picks).size !== picks.length ||
      picks.some(pick => !Number.isSafeInteger(pick) || pick < 0 || pick >= question.options.length) ||
      picks.length > 1 && !question.multiSelect ||
      other !== undefined && (!question.allowOther || typeof other !== 'string' || !other.trim() || other.length > 2000) ||
      !picks.length && other === undefined) throw new SuperAgentError(400, 'invalid_deferred_answer');
  }
}

/** The user message quotes the question it answers, so the original Session can read the decision without the card UI. */
export function quoteDeferredQuestion(question: string, answer: string) {
  return '> ' + question.replace(/\n/g, '\n> ') + '\n\n' + answer;
}

/** What the Web reads for one Wait; the answer fields only change through `answer`. */
export type DeferredAskView = { waitId: string; question: string; state: DeferredState; targetRevision: number; sourceRunId: string; createdAt: number;
  ask?: DeferredAsk; answerText?: string; answerOptionId?: string; answers?: DeferredAnswer[]; answerMessageId?: string; invalidated?: string };
export function deferredAskView({ waitId, question, state, targetRevision, sourceRunId, createdAt, ask, answerText, answerOptionId, answers, answerMessageId, invalidated }: DeferredRequest): DeferredAskView {
  return { waitId, question, state, targetRevision, sourceRunId, createdAt,
    ...(ask ? { ask } : {}), ...(answerText !== undefined ? { answerText } : {}), ...(answerOptionId ? { answerOptionId } : {}),
    ...(answers ? { answers } : {}),
    ...(answerMessageId ? { answerMessageId } : {}), ...(invalidated ? { invalidated } : {}) };
}

// Include the normalized invocation (flags such as --alias/--region), not only the params body.
export const operationDigest = (operation: DeferredOperation) =>
  digest(JSON.stringify([operation.connector, operation.name, operation.params, operation.args ?? []]));

export class DeferredRequests {
  constructor(private readonly documents: DocumentStore) {}

  async open(ref: DeferredRef, input: DeferredOpen, db?: TransactionContext): Promise<{ request: DeferredRequest; duplicate: boolean }> {
    if (!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(input.waitId) || !input.workRef || input.workRef.length > 200 ||
      typeof input.question !== 'string' || !input.question || !Number.isSafeInteger(input.targetRevision) ||
      (input.kind === 'approval' ? input.operation === undefined : (input.operation !== undefined) !== (input.delivery !== undefined)) ||
      input.operation !== undefined && operationDigest(input.operation) !== input.operationDigest ||
      input.operation !== undefined && (!/^[a-z0-9][a-z0-9_-]*$/.test(input.operation.connector) ||
        !/^[A-Za-z0-9][\w.-]*$/.test(input.operation.name) || typeof input.operation.params !== 'string' ||
        input.operation.args !== undefined && (!Array.isArray(input.operation.args) || !input.operation.args.every(value => typeof value === 'string')))) {
      throw new SuperAgentError(400, 'invalid_deferred_request');
    }
    if (input.ask !== undefined) checkAsk(input.ask, input.kind);
    if (input.delivery !== undefined && (input.kind === 'input' && !input.ask?.questions || !/^[a-z0-9][\w.-]{0,99}$/.test(input.delivery.kind) ||
      typeof input.delivery.target !== 'string' || !input.delivery.target || input.delivery.target.length > 500)) {
      throw new SuperAgentError(400, 'invalid_deferred_request');
    }
    if (input.workRef !== ref.workRefPrefix && !input.workRef.startsWith(ref.workRefPrefix + ':')) {
      throw new SuperAgentError(400, 'invalid_deferred_request');
    }
    return this.documents.transaction(async db => {
      const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, input.waitId, ref.owner, () => null, db);
      if (current.value) {
        if (immutable(current.value) !== immutable({ ...input, state: 'open', createdAt: 0 } as DeferredRequest)) {
          throw new SuperAgentError(409, 'deferred_request_conflict');
        }
        return { request: current.value, duplicate: true };
      }
      const request: DeferredRequest = { ...input, createdAt: Date.now(), state: 'open' };
      await this.documents.write(scope, input.waitId, ref.owner, current.revision, request, db);
      const index = await this.documents.readForUpdate<string[]>(indexScope, input.workRef, ref.owner, () => [], db);
      if (!index.value.includes(input.waitId)) {
        await this.documents.write(indexScope, input.workRef, ref.owner, index.revision, [...index.value, input.waitId], db);
      }
      return { request, duplicate: false };
    }, db);
  }

  async read(ref: DeferredRef, waitId: string, db?: TransactionContext) {
    const request = (await this.documents.read<DeferredRequest | null>(scope, waitId, ref.owner, () => null, db)).value;
    return request && inScope(ref, request) ? request : undefined;
  }

  async list(ref: DeferredRef, workRef: string, db?: TransactionContext) {
    const { value } = await this.documents.read<string[]>(indexScope, workRef, ref.owner, () => [], db);
    const requests = await Promise.all(value.map(async waitId => (await this.read(ref, waitId, db))));
    return requests.filter((request): request is DeferredRequest => !!request);
  }

  /** The human answer. Input waits become `answered`; approvals become `approved` or `denied`. A repeat returns the first receipt. */
  async answer(ref: DeferredRef, input: { waitId: string; role: string; text: string; answerEventId?: number; answerMessageId?: string } & DeferredChoice, db?: TransactionContext) {
    if (typeof input.text !== 'string' || !input.text) throw new SuperAgentError(400, 'invalid_deferred_answer');
    return this.documents.transaction(async db => {
      const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, input.waitId, ref.owner, () => null, db);
      const request = current.value;
      if (!request || !inScope(ref, request)) throw new SuperAgentError(404, 'deferred_request_not_found');
      if (request.recipientRole !== input.role) throw new SuperAgentError(403, 'deferred_answer_forbidden');
      if (request.state === 'invalidated') throw new SuperAgentError(409, 'deferred_request_closed');
      if (input.optionId !== undefined && !request.ask?.options?.some(option => option.id === input.optionId)) {
        throw new SuperAgentError(400, 'invalid_deferred_answer');
      }
      if (request.ask?.questions) checkAnswers(request.ask.questions, input.answers);
      else if (input.answers !== undefined) throw new SuperAgentError(400, 'invalid_deferred_answer');
      // An option or structured answer is part of the answer: the same text under another choice is a different answer.
      const answerDigest = digest((input.optionId === undefined ? input.text : input.text + '\n' + input.optionId) +
        (input.answers ? '\n' + JSON.stringify(input.answers) : ''));
      if (request.state !== 'open') {
        if (request.answerDigest === answerDigest) return { state: request.state, duplicate: true as const };
        throw new SuperAgentError(409, 'deferred_already_answered');
      }
      const state: DeferredState = request.kind === 'input' ? 'answered' : input.text === 'approve' ? 'approved' : 'denied';
      if (request.kind === 'approval' && input.text !== 'approve' && input.text !== 'deny') throw new SuperAgentError(400, 'invalid_deferred_answer');
      const next: DeferredRequest = { ...request, state, answerText: input.text, answerDigest,
        ...(input.optionId !== undefined ? { answerOptionId: input.optionId } : {}),
        ...(input.answers ? { answers: input.answers } : {}),
        ...(input.answerMessageId !== undefined ? { answerMessageId: input.answerMessageId } : {}),
        ...(input.answerEventId !== undefined ? { answerEventId: input.answerEventId } : {}) };
      await this.documents.write(scope, input.waitId, ref.owner, current.revision, next, db);
      return { state, duplicate: false as const };
    }, db);
  }

  /** Spends the local permit before launch after the call proved the same immutable digest. */
  async consume(ref: DeferredRef, waitId: string, operation: DeferredOperation, db?: TransactionContext) {
    return this.documents.transaction(async db => {
      const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, waitId, ref.owner, () => null, db);
      const request = current.value;
      if (!request || !inScope(ref, request) || request.operationDigest !== operationDigest(operation)) return false;
      if (request.state === 'consumed') return true;
      if (request.state !== 'approved') return false;
      await this.documents.write(scope, waitId, ref.owner, current.revision, { ...request, state: 'consumed' as const }, db);
      return true;
    }, db);
  }

  /**
   * The delivery Effect's permit, read immediately before the external call. An approval or a
   * structured answer is spent here, so a revoke afterwards is too late; a denial stays denied.
   * Undefined means nothing may be delivered.
   */
  async claimDecision(ref: DeferredRef, waitId: string, operation: DeferredOperation, db?: TransactionContext): Promise<DeferredDecision | undefined> {
    return (await this.admitDecision(ref, waitId, operation, db))?.decision;
  }

  async admitDecision(ref: DeferredRef, waitId: string, operation: DeferredOperation, db?: TransactionContext): Promise<DeferredAdmission | undefined> {
    return this.documents.transaction(async db => {
      const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, waitId, ref.owner, () => null, db);
      const request = current.value;
      if (!request || !inScope(ref, request) || !request.delivery || request.operationDigest !== operationDigest(operation)) return undefined;
      if (request.state === 'denied') return { decision: 'deny' };
      const decision = request.kind === 'input' ? 'answer' : 'approve';
      const decided = request.kind === 'input' ? 'answered' : 'approved';
      if (request.state !== decided && request.state !== 'consumed') return undefined;
      // A second admission advances the revision so the first cannot release its in-flight permit.
      const consumed = await this.documents.write(scope, waitId, ref.owner, current.revision, { ...request, state: 'consumed' as const }, db);
      if (request.state === 'consumed') return { decision, alreadySpent: true };
      return { decision, release: async settlement => {
        await this.documents.write(scope, waitId, ref.owner, consumed.revision, request, settlement);
      } };
    }, db);
  }

  /** The person withdraws one wait before its answer is spent. Returns the state the wait ends in. */
  async revoke(ref: DeferredRef, waitId: string, reason: string, db?: TransactionContext): Promise<DeferredState> {
    return this.documents.transaction(async db => {
      const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, waitId, ref.owner, () => null, db);
      const request = current.value;
      if (!request || !inScope(ref, request)) throw new SuperAgentError(404, 'deferred_request_not_found');
      if (!['open', 'approved', 'answered'].includes(request.state)) return request.state;
      await this.documents.write(scope, waitId, ref.owner, current.revision, { ...request, state: 'invalidated', invalidated: reason }, db);
      return 'invalidated';
    }, db);
  }

  async consumeInput(ref: DeferredRef, waitId: string, eventId: number | string, db?: TransactionContext) {
    const consume = async (db: TransactionContext) => {
      const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, waitId, ref.owner, () => null, db);
      const request = current.value;
      if (!request || !inScope(ref, request) || request.kind !== 'input' ||
        (typeof eventId === 'number' ? request.answerEventId : request.answerMessageId) !== eventId) return false;
      if (request.state === 'consumed') return true;
      if (request.state !== 'answered') return false;
      await this.documents.write(scope, waitId, ref.owner, current.revision, { ...request, state: 'consumed' as const }, db);
      return true;
    };
    return db ? consume(db) : this.documents.transaction(consume);
  }

  async rejectInput(ref: DeferredRef, waitId: string, eventId: number | string, reason: string, db: TransactionContext) {
    const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, waitId, ref.owner, () => null, db);
    const request = current.value;
    if (!request || !inScope(ref, request) || request.kind !== 'input' || request.state !== 'answered' ||
      (typeof eventId === 'number' ? request.answerEventId : request.answerMessageId) !== eventId) return;
    await this.documents.write(scope, waitId, ref.owner, current.revision, { ...request, state: 'invalidated', invalidated: reason }, db);
  }

  /** A replacement question only closes unanswered input Waits. Ending work closes every active Wait. */
  async invalidate(ref: DeferredRef, workRef: string, reason: string, db?: TransactionContext, openInputOnly = false) {
    await this.documents.transaction(async db => {
      const index = await this.documents.readForUpdate<string[]>(indexScope, workRef, ref.owner, () => [], db);
      for (const waitId of index.value) {
        const current = await this.documents.readForUpdate<DeferredRequest | null>(scope, waitId, ref.owner, () => null, db);
        if (!current.value || !inScope(ref, current.value) || !['open', 'approved', 'answered'].includes(current.value.state)) continue;
        if (openInputOnly && (current.value.kind !== 'input' || current.value.state !== 'open')) continue;
        await this.documents.write(scope, waitId, ref.owner, current.revision, { ...current.value, state: 'invalidated' as const, invalidated: reason }, db);
      }
    }, db);
  }

  /** The newest request for this exact operation, used to honour one approval once. */
  async find(ref: DeferredRef, workRef: string, operation: DeferredOperation, db?: TransactionContext) {
    const who = operationDigest(operation);
    const requests = await this.list(ref, workRef, db);
    return requests.findLast(request => request.operationDigest === who);
  }
}
