// Wire contract of /api/chief/v1. The Python side (chief_time/web_api.py) emits exactly these
// camelCase fields from existing core reads; nothing here is a second state model.

export type ChiefMode = 'auto' | 'manual' | 'stopped';
export type TodoMode = 'auto' | 'manual' | 'paused';
export type TodoStatus = 'pending' | 'active' | 'reviewing' | 'blocked' | 'completed' | 'cancelled';
export type Epoch = number; // seconds, as stored by the core

export interface Served {
  profileId: string;
  generation: number;
  servedAt: Epoch;
  serviceVersion: string;
}

export interface ProfileDto {
  bindingPresent?: boolean;
  id: string;
  mode: ChiefMode;
  health: string;
  generation: number;
  observedAt: Epoch | null;
  frozen: boolean; // profile exported; every mutation is rejected by the core
}

export interface MemberDto {
  memberId: string;
  handle: string;
  address: string;
  role: 'chief' | 'worker';
  todoId: string | null;
  status: string; // native observation, 'controller' or 'unobserved'
  mode: string;
  worktree: string;
  nativeSession: string | null;
}

export type MessageKind =
  | 'human_input' | 'dispatch' | 'worker_post' | 'native_reply'
  | 'native_input' | 'terminal_output' | 'decision' | 'management_record';

export interface MessageDto {
  id: string; // stable: input:<id> | action:<id> | native:<id> | outbox:<id>
  kind: MessageKind;
  speaker: string;
  displayName: string | null;
  target: string | null;
  todoId: string | null;
  body: string; // full text, never truncated by the server
  created: Epoch;
  state: string | null; // queued | processed | prepared | delivered | replied | unknown | ...
  runtimeState: string | null;
  replyId: string | null;
  threadId: string | null;
  source: string | null;
  relation: string | null; // e.g. chief-wake:<wake id> on the Chief's native reply to that wake
  feedbackReceipt?: PostMessageResult;
  deliveryTodoIds: string[]; // reviewed Todos whose verdict this Chief wake settled
}

export interface RookLinkDto {
  task: string; // RK-<id>
  revision: number;
  status: string;
  specVersion: string | null;
  specConfirmed: boolean;
  observed: Epoch;
  error: string | null;
  link: string;
  fresh: boolean;
}

export interface DecisionDto {
  id: string;
  question: string;
  basis: string | null;
}

export interface DeliveryReviewDto {
  id: string;
  state: 'open' | 'passed' | 'failed' | 'invalidated' | string;
  headSha: string | null;
  baseSha: string | null;
  target: { host: string; project: string; mr: number; required_checks: string[] } | null;
  reviewer: string;
  reviewerHandle: string;
  reason: string | null;
  method: string | null; // labelled lines from the reviewer's reply body; null when absent
  result: string | null;
  omissions: string | null;
  risks: string | null;
  recommendation: string | null;
  messageId: string | null;
  messageExcerpt: string;
  messageTruncated: boolean;
  current: boolean;
  updated: Epoch;
}

export type GoalState = 'aligning' | 'review' | 'running' | 'needs_you' | 'acceptance' | 'complete' | 'paused' | 'cancelled';

export interface CriterionDto {
  id: string;
  text: string;
  check: string[] | null; // the command Core runs for it; without one an independent Review judges it
  workflow?: { version: string; bundleDigest: string; inputsSha256: string } | null;
  result: 'passed' | 'failed' | 'waived' | null; // null: no evidence for the current commit
  method: 'command' | 'review' | 'person' | 'workflow';
  ref?: string | null;
  candidate: string | null;
  why: string | null;
}

export interface GoalDraftDto {
  revision: number;
  goal: string;
  specRef: string;
  authority: string[];
  basis: string;
  created: Epoch;
  chiefAccepts: boolean; // confirming lets the Chief accept the result in the user's place
  criteria: Pick<CriterionDto, 'id' | 'text' | 'check' | 'workflow'>[];
}

/** What the user can do with a Task itself. Nothing is erased. */
export type TaskAct = 'authorize' | 'pause' | 'resume' | 'cancel' | 'reopen';
export interface GoalActionInput {
  todoId: string;
  action: 'confirm' | 'discard' | 'accept' | TaskAct;
  revision: number; // the draft the user read; otherwise the Todo revision
  seen: string; // for accept the evidence the user read, else empty
}

export interface TodoDto {
  id: string;
  project: string;
  goal: string;
  acceptance: string;
  priority: number;
  status: TodoStatus;
  mode: TodoMode;
  revision: number;
  goalState?: GoalState; // absent from a Core older than this Web, like the two below
  criteria?: CriterionDto[]; // of the Goal in force; empty while no Goal is confirmed
  evidenceSeen?: string | null; // set while the user can accept: what the criteria above showed
  goalDraft?: GoalDraftDto | null; // proposed by the Chief, in force only after the user confirms it
  specRef: string;
  nextAction: string;
  topicId: string | null;
  dependsOn: string[];
  unmetDependencies: string[];
  decision: DecisionDto | null;
  decisionAnswer: { id: string; question: string; answer: string } | null;
  evidence: string[];
  authority: string[];
  eligible: boolean;
  rook: RookLinkDto | null;
  localOnly: boolean; // a Rook account is configured but this Todo has no Rook task: history, not a Rook task
  workers: string[]; // member ids
  latestReview: DeliveryReviewDto | null;
  contributions: ContributionDto[]; // recorded actors only; empty means none was recorded
  updated: Epoch;
}

export interface AskDto {
  id: string; // decision id; the inline card is the message outbox:decision:<id>
  todoId: string;
  question: string;
  basis: string;
  options: string[]; // answer labels offered by the Chief; any other reply is always allowed
  created: Epoch;
  revision: number; // the Todo revision an answer must carry
  state: 'open' | 'answered' | 'superseded' | string; // only an open Ask offers answer controls
  agentId: string | null; // null: a Thread-level Ask, never counted as an Agent
  kind: 'product' | 'merge' | 'scope' | 'retire' | string;
  candidate: string | null; // the exact candidate this Ask was written against
  checklist: string[]; // structured gate items; absent on legacy rows
  reportRef: string | null; // artifact id of the report the Ask rests on
  reportVersionId: string | null; // the version bound when the Ask was written; null if not recorded
}

export interface PipelineDto {
  id: string;
  name: string;
  currentId: string | null;
  candidateIdentity?: { todoId: string; attemptId: string | null; candidate: string | null; sealed: boolean };
  localReview?: { candidate: string; base: string; artifact: string; turn: string };
  directRuntime?: { epoch: number; sequence?: number; event: { kind: string; runtime?: string; model?: string;
    outcome?: string; to?: string; nativeTurnId?: string; requestKind?: string } };
  dispatches?: Array<{ id: string; state: string; address: string | null;
    report: { candidate: string; message: string } | null }>;
  delivery?: { status: "live"; version: string; run: string; verifiedAt: Epoch; unrecordedGates: string[] };
  observed?: { blockedReason: string | null };
  /** The verification command that runs now, which may take hours. */ checking?: { command: string; index: number; total: number; since: Epoch };
  workerObservation?: { stage: string; runtime: string; dispatch: string; updatedAt: Epoch; source?: 'hc';
    state: 'dispatched' | 'received' | 'finished' | 'candidate_reported' | 'failed' | 'unconfirmed' };
  stages: Array<Omit<PhaseDto,'status'> & {
    status: PhaseDto['status'] | 'unverified';
    todoId: string | null;
    created?: Epoch | null; // first Core write of this stage; no transition ledger exists
    updated: Epoch | null;
    observed?: { status:string; candidate:string; source:string; updated:Epoch; run?:string; mergeCommit?:string };
    startupBlocker?: { reason: 'directory_trust' | 'hooks_review'; address: string; worktree: string; actor: 'workspace_operator' };
    receipt?: { source: 'operator-readback' | 'core-review' | 'core-merge';
      candidate: string; ref: string; merge_commit?: string; environment?: string;
      upload_id?: string; evaluation_id?: string; deployment_id?: string };
  }>;
}

export interface WorkItemDto {
  id: string;
  title: string;
  status: 'pending' | 'active' | 'reviewing' | 'accepted' | 'blocked' | string;
  ordinal: number;
  nextStep: string;
  evidence: string[];
}

export interface PhaseDto {
  id: string;
  title: string;
  status: 'pending' | 'active' | 'reviewing' | 'completed' | 'blocked' | string;
  ordinal: number;
  acceptance: string;
  evidence: string[];
}

export interface ManagementFactDto {
  id: string;
  at: Epoch;
  agentId: string | null; // null: a Thread-level judgment
  kind: 'supervision' | 'milestone' | string;
  title: string;
  reason: string;
  action: string;
  result: string;
  nextStep: string;
  refs: { kind: string; id: string; label: string; versionId: string | null }[];
}

export type AgentGroup = 'pending' | 'active' | 'retiring' | 'ended';

export interface AgentDto {
  id: string; // stable logical member id
  handle: string;
  address: string;
  runtime: string;
  launch?: {
    entryPoint: string; cwd?: string; model?: string; modelSource?: string; configurationSource?: string;
    sandbox?: string; sandboxProvenance?: string; approval?: string; approvalProvenance?: string;
  } | null;
  nativeStatus: string; // the runtime's own state; never a delivery or acceptance claim
  group: AgentGroup;
  asks: string[];
  todoId: string | null;
  goal: string;
  conclusion: string; // the Todo status label, not a Chief judgment
  nextAction: string;
  evidence: string[];
  lastReceipt: { id: string; kind: string; state: string; updated: Epoch } | null;
  worktree: string;
  nativeSession: string | null;
  routeState: string;
  updated: Epoch;
  currentWorkItem: WorkItemDto | null; // the Agent's own current item, never another Agent's
  checklist: WorkItemDto[];
  nextStep: string; // the current item's next step, or empty when none is recorded
}

export interface ThreadCounts {
  active: number; // Agents with unfinished execution or management responsibility, pending included
  pending: number; // distinct Agents with at least one open Ask
  asks: number;
  threadAsks: number;
  retiring: number;
}

export interface ArtifactBase {
  id?: string; // stable artifact id; absent on a thread-only citation with no Todo owner
  versionId?: string; // the exact pinned version this entry reports
  title: string;
  category?: 'design' | 'code' | 'review' | 'backtest' | 'report' | 'screenshot' | 'other' | string;
  taskId?: string; // owning Todo
  state?: 'current' | 'pending' | 'verified' | 'invalid' | string; // projected from links, not stored
  provenance?: { sourceKind: string; sourceId: string | null; pinnedBy: string };
  requests: string[];
  threadRef?: string; // thread.json read address for a citation with no SQLite artifact
}
export type ArtifactDto =
  | (ArtifactBase & { path: string; sha256: string; size: number; current: boolean | null })
  | (ArtifactBase & { url: string; version: string; current: boolean | null });

export interface ArtifactReadDto {
  id?: string;
  versionId?: string;
  state?: string;
  title: string;
  category?: string;
  taskId?: string | null;
  path?: string;
  url?: string;
  version?: string;
  sha256?: string;
  current: boolean | null; // null for a link: there are no pinned bytes to compare
  content: string | null;
  size?: number; // the version read, not the list entry's latest version
  provenance?: { sourceKind: string; sourceId: string | null; pinnedBy: string };
}

export type WorkStatus = 'completed' | 'paused' | 'active' | 'waiting' | 'not_started' | 'blocked';

export interface StalledDto {
  todoId: string;
  goal: string;
  lastProgress: Epoch; // the last real progress, never the wait deadline
  due: Epoch | null; // the overdue scheduled wait, when that is why this Todo is listed
  limitSeconds: number;
}

export interface ContributionDto {
  actor: string;
  action: string;
  state: string;
  at: Epoch;
  ref: string;
  count: number;
}

export interface ProgressDto {
  done: number;
  total: number; // cancelled work is excluded
  blocked: number;
  currentGoal: string;
  currentStatus: TodoStatus | '';
}

export interface DecisionPreviewDto {
  firstId: string; // canonical Ask id for the locator
  firstQuestion: string;
  threadAsks: number;
}

export interface ManagementActionDto {
  id: string;
  kind: 'dispatch' | 'launch' | 'merge' | 'retire' | 'review' | 'decision' | 'binding' | string;
  todoId: string | null;
  workerId: string | null;
  decisionId: string | null; // set on decision rows; locates the canonical Ask
  actor: string;
  target: string; // the Agent handle / Todo id this action names, never a raw member id
  body: string;
  state: string;
  effect: string;
  created: Epoch;
}

export type ExecutionSource = 'native' | 'magpie' | 'direct' | 'custom';
export interface RuntimeBindingDto {
  ref: string; kind: RuntimeDto['kind']; effort?: string; source?: ExecutionSource; model?: string | null;
}
export interface RuntimeChoicesDto {
  defaults?: Partial<Record<"chief" | "development", RuntimeBindingDto>>;
  /** From the selected Core. Older peers may not yet return this public snapshot. */
  magpieProvider?: { endpoint: string; state: 'ready' | 'unavailable' | 'unconfigured'; port?: number; configuredPort?: number; credentialed?: boolean; models: {id:string;label:string}[]; error: string | null };

  choices: {
    id: string; name: string; kind: RuntimeDto['kind']; source: ExecutionSource; ready: boolean;
    models: {id: string; label: string; efforts?: string[]}[];
    modelPolicy: 'optional' | 'required' | 'hidden';
    url?: string; revision?: string;
    configuredProvider?: string;
    configuredModel?: string;
    reason: string | null;
  }[];
  magpie: boolean;
  nativeStartup: 'not-tested';
}
export interface RuntimeDto {
  name: string;
  ref: string;
  version: string;
  kind: 'claude-code' | 'codex' | 'pi';
  registeredAt: Epoch;
  entryStatus: 'entry-verified' | 'missing' | 'changed';
  nativeStartup: 'not-tested';
}

export interface ThreadDto {
  chiefSessionModel?: string | null;
  runtimeBindings?: Record<string,RuntimeBindingDto>;
  workbenchStart?: "observe" | "configure" | "start" | "resume" | "running" | "lost" | "waiting" | "inactive";
  pipeline?: PipelineDto | null;
  developmentBot?: { id: string; name: string; version: string };
  feedbackCandidate?: { action: string; candidate: string } | null;
  supervision?: {
    state: 'unregistered' | 'watching' | 'waiting' | 'paused' | 'ended';
    lastCheckedAt?: Epoch;
    nextCheckAt?: Epoch;
    nextCheckDue?: boolean;
  } | null;
  supervisionBacklog?: {
    pendingCount: number;
    candidateCount: number;
    oldestQueuedAt: Epoch;
    claimedAt: Epoch;
    delayed: boolean;
  } | null;
  createdAt?: Epoch | null; // recorded handoff time; do not infer from updated
  deliveryDueAt?: Epoch | null;
  deliveredAt?: Epoch | null;
  project: string | null;
  title: string | null;
  source: string | null;
  goal: string;
  chiefStart?: ChiefStart | null; // the last real start blocker, kept across reopen
  progress: ProgressDto;
  phases: PhaseDto[]; // the recorded plan; empty means none was recorded
  planState: 'recorded' | 'none' | string;
  managementFacts: ManagementFactDto[];
  artifacts: ArtifactDto[];
  workStatus: WorkStatus;
  stalled: StalledDto[];
  agents: AgentDto[];
  asks: AskDto[]; // open decisions only; counts and Agent ownership read these
  historyAsks: AskDto[]; // answered or superseded, read-only history
  counts: ThreadCounts;
  conclusion: string;
  chiefConclusion: string;
  updated: Epoch;
}

export interface AgentDetailDto {
  agent: AgentDto;
  events: MessageDto[];
}

export interface NativeSnapshotDto {
  memberId: string;
  address: string;
  observedAt: Epoch;
  nativeStatus: string;
  routeState: string;
  text: string;
  complete: boolean;
  truncated: boolean;
}

export interface StateDto {
  served: Served;
  profile: ProfileDto;
  members: MemberDto[];
  todos: TodoDto[];
  messages: MessageDto[];
  messageLimit: number;
  patrolCount: number;
  management: ManagementActionDto[];
  unreadOutbox: number;
  thread: ThreadDto;
  wake: { id: string; state: string } | null;
  rookConfigured: boolean;
}

export interface StateQuery {
  todo?: string;
  thread?: string;
  limit?: number; // server clamps to 1..500
  includePatrol?: boolean;
}

export interface TopicDto {
  id: string;
  goal: string;
  brief: string;
  cursor: number;
  created: Epoch;
  updated: Epoch;
  todos: string[];
  pendingEvents: number;
}

export interface MemoryDto {
  id: string;
  kind: string;
  scope: string;
  source: string;
  updated: Epoch;
}

export interface MemoryDetailDto extends MemoryDto {
  body: string;
}

export interface TodoDetailDto {
  todo: TodoDto;
  topic: TopicDto | null;
  members: MemberDto[];
  timers: { id: string; due: Epoch }[];
  memory: MemoryDto[];
  decisionMemory?: { authority: 'none'; notes: (MemoryDto & { truncated: 0 | 1 })[] };
  worktrees: { path: string; branch: string; state: string }[];
}

export interface PostMessageInput {
  recipient: '@chief' | '@task';
  kind?: 'note' | 'repair';
  action?: string;
  candidate?: string;
  evidence?: string;
  body: string;
  messageId: string; // 32 lowercase hex, chosen by the client before the first attempt
}

export interface PostMessageResult {
  messageId: string;
  state: string;
  target: string;
  todoId?: string;
  profileId?: string;
  acceptedAt?: Epoch;
  dispatch?: string;
  inputReceipt?: { nativeTurnId: string };
  verification?: string;
  verificationStage?: 'local-review' | 'review';
  candidate?: string;
}

export interface AnswerDecisionInput {
  todoId: string;
  decisionId: string;
  expectedRevision: number;
  answer: string;
}

export type ApiErrorCode =
  | 'invalid' // 400
  | 'unauthenticated' // 401
  | 'forbidden' // 403
  | 'not_found' // 404
  | 'conflict' // 409: stale revision, different payload for the same id, frozen profile
  | 'ended' // 409 from the native reader: the terminal session finished
  | 'identity_changed' // 409 from the native reader: the terminal now belongs to another session
  | 'unavailable' // 503
  | 'unknown'; // the request may or may not have taken effect; read back before acting again

export interface ApiErrorBody {
  error: { code: ApiErrorCode; message: string };
}

export interface ChiefApi {
  getState(query: StateQuery, signal?: AbortSignal): Promise<StateDto>;
  getMemory(signal?: AbortSignal): Promise<MemoryDto[]>;
  getMemoryItem(id: string, signal?: AbortSignal): Promise<MemoryDetailDto>;
  getTodo(id: string, signal?: AbortSignal): Promise<TodoDetailDto>;
  postMessage(input: PostMessageInput): Promise<PostMessageResult>;
  answerDecision(input: AnswerDecisionInput): Promise<TodoDto>;
  actOnGoal(input: GoalActionInput): Promise<TodoDto>;
  getAgent(id: string, signal?: AbortSignal): Promise<AgentDetailDto>;
  getNative(id: string, signal?: AbortSignal): Promise<NativeSnapshotDto>;
  getArtifact(ref: string, version?: string | null, signal?: AbortSignal): Promise<ArtifactReadDto>;
  addArtifact(input: { path: string; url: string; title: string }): Promise<ArtifactDto>;
  startChief(): Promise<ChiefStart>;
}

export interface ChiefStart {
  state: string; // started | running | waiting_for_native_readiness | blocked | unavailable
  address?: string | null;
  reason?: string;
  // A known native screen the Chief terminal stopped on; only the user answers it.
  prompt?: 'hooks_review' | 'update' | 'directory_trust' | null;
  herdr?: { state: string; space?: string; tab?: string; keep?: boolean; reason?: string };
}

/** The user's inbox belongs to the Workspace; `id` is the card to open in the Thread, empty when the Thread itself is the place. */
export interface InboxItemDto {
  kind: 'answer' | 'align' | 'decide' | 'fix' | 'resume' | 'accept';
  id: string;
  title: string;
  since: Epoch | null;
}

export type ThreadSummary = { thread: string; unavailable: true } | {
  pipeline?: Pick<PipelineDto, "id" | "name"> | null;
  delivery?: PipelineDto["delivery"];
  thread: string;
  unavailable?: false;
  project: string;
  channel?: string | null; // recorded at admission; absent means 未归属
  stage?: { id: string; title: string; status: PipelineDto['stages'][number]['status'] } | null;
  title: string;
  source: string | null;
  goal: string;
  chief: { mode: ChiefMode; health: string; bound: boolean };
  chiefStart?: ChiefStart | null;
  counts: ThreadCounts;
  goalsForUser?: number; // Goals that wait for the user's confirmation or acceptance outside an Ask
  inbox?: InboxItemDto[]; // absent from an older Core
  progress: ProgressDto;
  decision: DecisionPreviewDto;
  workStatus: WorkStatus;
  stalled: StalledDto[];
  conclusion: string;
  chiefConclusion: string;
  updated: Epoch;
  ended: boolean;
};

export interface ChannelDto { name: string; repo: string; worktreeRoot: string }

export type CreatedThread = Extract<ThreadSummary, { unavailable?: false }> & { start: ChiefStart };
