// One state read carries two different kinds of data. They are split here, once, and never mixed again:
//  - records: what Core stores and only changes on a decision or a receipt (Goals, criteria, stages, messages);
//  - execution: what was running when Core was read. It is read-only, goes stale, and never proves delivery.
import type { AgentDto, PipelineDto, StateDto, ThreadDto } from '../../api/types.ts';
import { candidateEvidence } from '../report.ts';

type Stage = PipelineDto['stages'][number];
export interface StageRecord {
  id: string; title: string; acceptance: string; status: Stage['status'];
  startedAt: number | null; recordedAt: number | null;
}
export interface TaskRecords {
  goals: StateDto['todos'];
  messages: StateDto['messages'];
  facts: ThreadDto['managementFacts'];
  hasPipeline: boolean;
  currentStage: string | null;
  stages: StageRecord[];
}
export interface ExecutionReading {
  readAt: number;
  stale: boolean; // the connection is down: this is the last reading, not the present
  agents: AgentDto[];
  worker: NonNullable<PipelineDto['workerObservation']> | null;
  seenStages: Record<string, number>; // when an outside system was last seen at a stage
  blockedReason: string | null;
  supervision: ThreadDto['supervision'];
}

export function recordsOf(state: StateDto): TaskRecords {
  const { pipeline, phases, managementFacts } = state.thread;
  const status = candidateEvidence(state).stageStatus;
  const stages: StageRecord[] = pipeline
    ? pipeline.stages.map(p => ({ id: p.id, title: p.title, acceptance: p.acceptance, status: status(p), startedAt: p.created ?? null, recordedAt: p.updated }))
    : [...phases].sort((a, b) => a.ordinal - b.ordinal).map(p => ({ id: p.id, title: p.title, acceptance: p.acceptance, status: p.status, startedAt: null, recordedAt: null }));
  return { goals: state.todos, messages: state.messages, facts: managementFacts, hasPipeline: Boolean(pipeline), stages,
    currentStage: pipeline ? pipeline.currentId : stages.find(p => ['active', 'reviewing', 'blocked'].includes(p.status))?.id ?? null };
}

export function executionOf(state: StateDto, stale: boolean): ExecutionReading {
  const { pipeline, agents, supervision } = state.thread;
  return { readAt: state.served.servedAt, stale, agents, supervision, worker: pipeline?.workerObservation ?? null,
    seenStages: Object.fromEntries((pipeline?.stages ?? []).flatMap(p => p.observed ? [[p.id, p.observed.updated]] : [])),
    blockedReason: pipeline?.observed?.blockedReason ?? null };
}
