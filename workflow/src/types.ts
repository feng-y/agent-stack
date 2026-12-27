import type { Catalog, Definition } from './definition.js';

/** What the service stores and a page shows. Types only, so a browser can use them. */
export type Mode = 'real' | 'simulate';
export type Scenario = 'pass' | 'fail' | 'unknown';
export type NodeStatus = 'pending' | 'running' | 'waiting' | 'unknown' | 'succeeded' | 'skipped' | 'failed' | 'cancelled';
export type NodeRun = { status: NodeStatus; attempt: number; startedAt?: number; endedAt?: number; note?: string; outputs?: Record<string, unknown>;
  operationId?: string; childRun?: string; /** Earlier rounds of a repeated workflow, oldest first. */ rounds?: string[]; waits?: 'approval' | 'time' | 'child'; until?: number; subject?: Record<string, unknown> };
export type Run = {
  id: string; workflow: string; title: string; mode: Mode; by: string; correlation?: unknown; threadId?: string; receiptSequence?: number; protectedOps?: string[];
  status: 'running' | 'succeeded' | 'failed' | 'cancelled'; note: string; at: string; createdAt: number; updatedAt: number; endedAt?: number;
  bundleDigest?: string;
  /** Everything the run may use, fixed at its start. A later version, tag or adapter does not reach it. */
  definition: Definition; workflows: Record<string, Definition>; catalog: Catalog; adapters: Record<string, string>;
  inputs: Record<string, string>; outputs?: Record<string, unknown>;
  /** What each gate says in a simulation; a gate that is not named passes. */
  scenarios: Record<string, Scenario>;
  nodes: Record<string, NodeRun>; trail: { at: number; node?: string; text: string }[];
  /** Where a failed run can go on. Absent when only a new run is honest. */
  retry?: string; parent?: { run: string; node: string; attempt: number };
};
export type ImportOrigin = { ref: string; digest: string; by: string; publishedAt: number };
export type Version = { n: number; hash: string; definition: Definition; publishedAt: number; by: string; bundleDigest?: string; origin?: ImportOrigin };
export type Saved = { id: string; revision: number; draft: Definition; updatedAt: number; versions: Version[]; default: number | null; origin?: ImportOrigin };
export type RunRow = Pick<Run, 'id' | 'workflow' | 'title' | 'mode' | 'status' | 'note' | 'at' | 'by' | 'createdAt' | 'updatedAt'> & { waiting: string | null; thread?: string };
