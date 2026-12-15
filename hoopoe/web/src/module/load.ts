import { errorCode } from '../api/error.ts';
import type { AgentDetailDto, ApiErrorCode, ChiefApi, StateDto } from '../api/types.ts';

export interface Snapshot {
  state: StateDto;
  agent: { id: string; data: AgentDetailDto } | { id: string; error: ApiErrorCode } | null;
}

// One consistent cycle: the Thread state and, when an Agent is selected, its timeline.
export async function loadSnapshot(api: ChiefApi, agent: string | null, signal: AbortSignal): Promise<Snapshot> {
  const detail = agent ? api.getAgent(agent, signal).then(
    data => ({ id: agent, data }),
    (error: unknown) => {
      if (errorCode(error) === 'unauthenticated') throw error;
      return { id: agent, error: errorCode(error) };
    },
  ) : null;
  const [state, loaded] = await Promise.all([api.getState({ includePatrol: false, limit: 200 }, signal), detail]);
  return { state, agent: loaded };
}
