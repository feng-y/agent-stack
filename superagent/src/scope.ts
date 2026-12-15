import { createHash } from 'node:crypto';
import { SuperAgentError } from './errors.js';

/** Isolation unit. Every durable component record belongs to exactly one scope. */
export type Scope = {
  module: string;
  owner: string;
  workRef?: string;
};

const modulePattern = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const unsafe = /[\uD800-\uDFFF\x00-\x1f\x7f]/u;

export function checkedScope(scope: Scope): Scope {
  if (!scope || typeof scope.module !== 'string' || !modulePattern.test(scope.module) ||
    typeof scope.owner !== 'string' || !scope.owner || scope.owner.length > 128 || unsafe.test(scope.owner) ||
    scope.workRef !== undefined && (typeof scope.workRef !== 'string' || !scope.workRef ||
      scope.workRef.length > 200 || unsafe.test(scope.workRef))) {
    throw new SuperAgentError(400, 'invalid_scope');
  }
  return scope;
}

/** Stable, bounded document id for a scope. */
export function scopeId(scope: Scope): string {
  checkedScope(scope);
  return createHash('sha256').update(JSON.stringify([scope.module, scope.owner, scope.workRef ?? null])).digest('hex');
}

/** Human-readable prefix used inside workRefs handed to application stores. */
export function scopeRef(scope: Scope): string {
  checkedScope(scope);
  return [scope.module, scope.owner, scope.workRef ?? ''].join('/');
}

export function sameScope(left: Scope, right: Scope): boolean {
  return left.module === right.module && left.owner === right.owner && (left.workRef ?? '') === (right.workRef ?? '');
}
