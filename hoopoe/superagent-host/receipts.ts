import { randomUUID } from 'node:crypto';
import { connect } from 'node:net';
import { setTimeout as sleep } from 'node:timers/promises';
import type { SuperAgent } from '@superagent/core';
import { DISPATCH, type Bridge } from './chief.ts';

/** `asks` are the open questions about this lane's native events. */
export type Lane = { todo: string; task: string; socket: string; asks: Array<{ id: string; about: string }> };
type Turn = { id: string; state: string; outcome: string | null; response: string };
type LaneState = {
  task: { id: string };
  pending: Array<{ id: string }>; turns: Turn[]; writer: unknown;
  requests: Array<{ id: string; kind: string; state: string; turn: string; detail?: string; questions?: unknown }>;
  events: Array<{ event: { kind: string; turnId?: string; detail?: string } }>;
};

const WAIT_MS = 30_000;
const RETRY_MS = 2_000;
const UNCONFIRMED_MS = 10 * 60_000;
const OPEN = new Set(['pending', 'claimed', 'unknown']);

/** One connection per request: a closing native host waits for every open one. */
function nativeCall<T>(socket: string, request: Record<string, unknown>, signal: AbortSignal): Promise<T> {
  return new Promise((done, fail) => {
    const id = randomUUID();
    const peer = connect({ path: socket, signal });
    let out = '';
    peer.setEncoding('utf8');
    peer.setTimeout(WAIT_MS + 15_000, () => peer.destroy(new Error('native host did not answer')));
    peer.on('error', fail);
    peer.on('close', () => fail(new Error('native host closed the connection')));
    peer.on('data', chunk => {
      out += chunk;
      if (!out.endsWith('\n')) return;
      peer.destroy();
      try {
        const reply = JSON.parse(out);
        if (reply.id !== id) throw new Error('native response did not match request');
        if (reply.ok) done(reply.data); else fail(new Error(reply.error));
      } catch (error) { fail(error); }
    });
    peer.write(JSON.stringify({ ...request, id }) + '\n');
  });
}

/**
 * Turns what the native host holds about each lane into events for the Todo's Chief. The host's state and the
 * EventLog decide what is still to be delivered, so a restart delivers it once.
 */
export function followLanes(agent: SuperAgent, bridge: Bridge, log: (entry: object) => void, unconfirmedMs = UNCONFIRMED_MS) {
  const reading = new Map<string, { lane: Lane; stop: AbortController; done: Promise<void> }>();

  /** Delivers what `state` shows. False when a turn settled before its own dispatch did. */
  async function deliver(profile: string, lane: Lane, state: LaneState, unknownSince: Map<string, number>): Promise<boolean> {
    const scope = { module: 'hoopoe', owner: profile, workRef: lane.todo };
    for (const ask of lane.asks) {
      const over = !state.requests.some(request => request.state === 'open' && ask.about === `native-request:${request.id}`)
        && !state.pending.some(turn => ask.about === `native-turn:${lane.task}:${turn.id}:unconfirmed`);
      if (!over) continue;
      const { code, reply } = await bridge({ op: 'withdraw_question', todo: lane.todo, decision: ask.id });
      if (code !== 0) throw new Error('withdraw_question: ' + reply.message);
    }
    const dispatchOf = async (turn: string) => (await agent.effects.list(scope))
      .find(effect => effect.kind === DISPATCH && (effect.input as { turn?: string }).turn === turn);
    const submit = async (eventId: string, kind: string, turn: string, payload: object) => {
      const sessionId = (await dispatchOf(turn))?.source?.sessionId;
      await agent.submit(scope, { eventId, source: 'native', kind, occurredAt: Date.now(), payload: { turn, ...payload },
        ...(sessionId ? { sessionId } : {}) });
      log({ todo: lane.todo, native: eventId });
    };
    const isNew = async (eventId: string) => !await agent.events.get(scope, eventId);
    let waiting = false;
    for (const turn of state.turns) {
      if (turn.state !== 'unknown') unknownSince.delete(turn.id);
      const eventId = `native-turn:${lane.task}:${turn.id}:`;
      if (turn.state === 'settled' && await isNew(eventId + 'settled')) {
        // The Chief drops a dispatch while its last one is open, so it hears of the result only after that one closed.
        if (OPEN.has((await dispatchOf(turn.id))?.state ?? '')) { waiting = true; continue; }
        const detail = state.events.find(({ event }) => event.kind === 'settled' && event.turnId === turn.id)?.event.detail;
        await submit(eventId + 'settled', 'native.settled', turn.id,
          { outcome: turn.outcome, response: turn.response, ...(detail ? { detail } : {}) });
      } else if (turn.state === 'unknown') {
        const since = unknownSince.get(turn.id) ?? Date.now();
        unknownSince.set(turn.id, since);
        if (Date.now() - since >= unconfirmedMs && await isNew(eventId + 'unconfirmed'))
          await submit(eventId + 'unconfirmed', 'native.unconfirmed', turn.id, { writer: state.writer });
      }
    }
    for (const { id, kind, state: answered, turn, detail, questions } of state.requests) {
      if (answered === 'open' && await isNew('native-request:' + id))
        await submit('native-request:' + id, 'native.request', turn, { request: id, requestKind: kind, detail, questions });
    }
    return !waiting;
  }

  async function read(profile: string, reader: { lane: Lane }, signal: AbortSignal): Promise<void> {
    // Only how long a turn has been unknown lives here: a restart counts its ten minutes again.
    const unknownSince = new Map<string, number>();
    let after = 0;
    let timeoutMs = 0; // The first pass, and one after a failure, reads the state at once.
    let failed = '';
    while (!signal.aborted) {
      const { lane } = reader;
      const { socket, task } = lane;
      const started = Date.now();
      let retry = false;
      try {
        const { settled } = await nativeCall<{ settled: { sequence: number } | null }>(socket, { op: 'wait', task, after, timeoutMs }, signal);
        after = settled?.sequence ?? after;
        // A host that is closing ends every wait early.
        retry = !settled && Date.now() - started < timeoutMs;
        // The newest receipt itself is on this page: it holds why a turn failed.
        const state = await nativeCall<LaneState>(socket, { op: 'state', task, after: Math.max(0, after - 1) }, signal);
        if (state.task?.id !== task) throw new Error('native state belongs to another Task');
        const delivered = await deliver(profile, lane, state, unknownSince);
        retry ||= !delivered;
        timeoutMs = delivered ? WAIT_MS : 0;
        failed = '';
      } catch (error) {
        const reason = String(error);
        // A lane stays unregistered until its first dispatch; say so once.
        if (!signal.aborted && reason !== failed) log({ lane: task, native: 'retry', error: reason });
        failed = reason;
        retry = true;
        timeoutMs = 0;
      }
      if (retry) await sleep(RETRY_MS, undefined, { signal }).catch(() => {});
    }
  }

  return {
    /** `null` means no native host is there now: the open readers keep trying it. */
    follow(profile: string, lanes: Lane[] | null | undefined): void {
      if (!lanes) return;
      for (const [task, reader] of reading) if (!lanes.some(lane => lane.task === task)) { reader.stop.abort(); reading.delete(task); }
      for (const lane of lanes) {
        const reader = reading.get(lane.task);
        if (reader) { reader.lane = lane; continue; }
        const stop = new AbortController();
        const entry = { lane, stop, done: Promise.resolve() };
        reading.set(lane.task, entry);
        entry.done = read(profile, entry, stop.signal);
      }
    },
    async stop(): Promise<void> {
      for (const reader of reading.values()) reader.stop.abort();
      await Promise.all([...reading.values()].map(reader => reader.done));
    },
  };
}
