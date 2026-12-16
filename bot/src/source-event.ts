/** A route is created by an operator, never installed from a foreign template. */
export type BotRoute = { source: string; account: string; channel: string; kind: string; skill: string };
export type BotSourceEvent = Omit<BotRoute,'skill'> & {
  id: string; root: string; text: string; occurredAt: number; topLevel: boolean
};

const atom = /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$/;
const routeKey = ['source','account','channel','kind'] as const;
const isObject = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === 'object' && !Array.isArray(value);
const valid = (value: unknown): value is string => typeof value === 'string' && atom.test(value);
export const sameRoute = (left: Omit<BotRoute,'skill'>, right: Omit<BotRoute,'skill'>) =>
  routeKey.every(key => left[key] === right[key]);

export function parseRoute(value: unknown): BotRoute {
  if (!isObject(value) || Object.keys(value).length !== 5 ||
      !valid(value.source) || !valid(value.account) || !valid(value.channel) || !valid(value.kind) ||
      typeof value.skill !== 'string' || !/^[a-z0-9][a-z0-9-]{0,99}$/.test(value.skill)) {
    throw new Error('invalid_bot_event_route');
  }
  return { source:value.source, account:value.account, channel:value.channel, kind:value.kind, skill:value.skill };
}

export function parseSourceEvent(value: unknown): BotSourceEvent {
  if (!isObject(value) || Object.keys(value).length !== 9 ||
      !valid(value.source) || !valid(value.account) || !valid(value.channel) || !valid(value.kind) ||
      !valid(value.id) || !valid(value.root) || typeof value.topLevel !== 'boolean' ||
      typeof value.text !== 'string' || !value.text.trim() || Buffer.byteLength(value.text) > 32768 ||
      typeof value.occurredAt !== 'number' || !Number.isSafeInteger(value.occurredAt) || value.occurredAt <= 0) {
    throw new Error('invalid_bot_source_event');
  }
  return { source:value.source, account:value.account, channel:value.channel, kind:value.kind,
    id:value.id, root:value.root, topLevel:value.topLevel, occurredAt:value.occurredAt, text:value.text };
}
