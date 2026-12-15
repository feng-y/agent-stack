import { createContext, useContext } from 'react';
import type { ChiefApi, StateDto } from '../api/types.ts';
import type { Snapshot } from './load.ts';
import type { DraftStore, ThreadRoute } from './types.ts';

export interface ChiefContextValue {
  api: ChiefApi;
  draftStore: DraftStore;
  snapshot: Snapshot;
  state: StateDto;
  route: ThreadRoute;
  go(patch: Partial<ThreadRoute>): void;
  refresh(): void;
}

export const ChiefContext = createContext<ChiefContextValue | null>(null);

export function useChief(): ChiefContextValue {
  const value = useContext(ChiefContext);
  if (!value) throw new Error('useChief outside ChiefModule');
  return value;
}
