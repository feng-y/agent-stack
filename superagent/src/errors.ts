/** The component's error type. Applications may re-export it as their own ChatError without a reverse dependency. */
export class SuperAgentError extends Error {
  constructor(public readonly status: number, public readonly code: string, public readonly fileId?: string, options?: ErrorOptions) {
    super(code, options);
  }
}

export function isSuperAgentError(error: unknown): error is SuperAgentError {
  return error instanceof SuperAgentError;
}
