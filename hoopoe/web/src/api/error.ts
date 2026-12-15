import type { ApiErrorCode } from './types.ts';

// Every ChiefApi implementation rejects with this, so the module can tell a stale revision (conflict)
// from a request whose effect is unknown without knowing the transport.
export class ChiefApiError extends Error {
  readonly code: ApiErrorCode;
  constructor(code: ApiErrorCode, message: string) {
    super(message);
    this.name = 'ChiefApiError';
    this.code = code;
  }
}

export function errorCode(error: unknown): ApiErrorCode {
  return error instanceof ChiefApiError ? error.code : 'unknown';
}
