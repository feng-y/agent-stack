# SuperAgent

A standalone, reusable always-on Agent execution component, based on the custom-build
architecture in Anthropic's [Building always-on agents](https://claude.com/resources/articles/building-always-on-agents)
and this repository's [anthropic-v1 acceptance contract](docs/anthropic-acceptance.md).
Rook, Hoopoe and other hosts consume SuperAgent's shared mechanisms; they never need
to depend on one another to use those mechanisms.

The ownership rule is simple: a capability reusable by other SuperAgent consumers belongs
in SuperAgent or its shared components/adapters; a capability specific to one application's
business belongs in that application. The host supplies its actual business facts, policy,
authorized decisions, tools, runtime adapter and output channel. The shared component owns
the reusable execution contracts and their durable state. See the [repository boundary](../AGENTS.md#superagent-shared-capability-boundary).

Apply this rule to new work as well as existing mechanisms:

- Authorization and native Answer/Approve: reuse permission, deferred continuation and
  Effect contracts; put missing generic grant/revocation/matching and request/receipt
  mechanisms in SuperAgent, not a host-owned second execution state machine.
  The host supplies the decision and policy; the runtime adapter supplies native facts.
- Environment repair: the shared environment component owns reusable checks/installers;
  application policy selects the authorized repair target. Native runtime restrictions
  continue to apply.
- Memory and learning: extend the existing shared memory machinery for reusable
  persistence, recall and evidence-based changes. Actual user/project memories and
  application-specific judgments remain scoped to their owners.

These are ownership boundaries, not claims that every listed mechanism is implemented.
The [implementation status](docs/implementation-status.md) and acceptance evidence establish
what exists. Migrate temporary host implementations into the appropriate shared owner,
retiring the duplicate path; do not create a parallel subsystem for each consumer.

## What it provides

- `EventLog`: durable per-event state with a stable id, duplicate detection, lease claim and
  acknowledge, and retry/backoff for failed runs.
- `TimerStore` / `TimerScheduler`: once and periodic schedules, cancel, pause/resume, missed-run
  coalescing, and atomic timer-to-event delivery.
- `MemoryStore`: durable memory shared across sessions and runs within a scope.
- `DeferredRequests` / `DeferredCoordinator`: durable approvals that survive restart and recheck
  permissions before the original operation resumes.
- `OutboxStore` / `OutboxDispatcher`: durable delivery records, unknown-receipt reconciliation,
  and no blind resend.
- `RunHost` / `RunPipeline`: session and run leases, claim fencing, recovery after process death.
- `EffectStore` / `EffectDispatcher`: durable external operations. A completed Run returns effect
  intents. They commit with the event ack and execute after commit through a host executor that
  rechecks authorization. An unknown outcome is resolved by status, idempotent requeue or a person,
  never by a blind resend. Every settlement wakes the source session with a receipt event. An
  intent recorded with `control` sends that receipt event to the model-free control lane instead,
  the same way a control timer does, so a deterministic host handler receives it and no Run starts.
- Native decisions: a completed Run returns `waits`, which open in the same transaction as its
  ack. An approval wait with a `delivery` turns the person's approve or deny into one delivery
  Effect. The dispatcher spends the wait with `claimDecision` right before the executor runs, so a
  `revoke` before that point settles the Effect denied without a call. `./adapters/native-interaction`
  provides `nativeDecisionExecutor` over a host `NativeInteractionPort`. It confirms only a receipt
  that names the same request with the expected recorded outcome, and leaves anything else unknown.
- `SuperAgent`: the facade that wires those pieces to one `DocumentStore` and one scope.

Every record is keyed by `{ module, owner, workRef }`. Cross-module collaboration requires an
explicit grant; records never leak through an implicit owner.

## Storage backends

`DocumentStore` is the only persistence dependency. Core never imports a database driver or an
application store.

| Backend | Use | Transaction context |
| --- | --- | --- |
| `SqliteDocumentStore` (`./adapters/sqlite`) | Local default, single host or shared file | `node:sqlite`, WAL, `BEGIN IMMEDIATE`, revision CAS |
| `MysqlDocumentStore` (`./adapters/mysql`) | Optional multi-instance deployment | Host passes a mysql2 pool; this package never imports mysql2 |
| `MemoryDocumentStore` (`./testing`) | Contract tests and isolated hosts only | In-process serialization |

`TransactionContext` is an opaque `{ handle }` produced by one store and passed back unchanged.
Adapters interpret their own handle; core does not. Each context belongs to one transaction of one
store instance and is valid only until that transaction ends.

Calls without a context never join an open transaction: `read` and `snapshot` see committed rows
only, and an independent `write` runs in its own transaction instead of disappearing with another
one's rollback. Reusing a transaction means passing its context; a nested transaction must pass it
explicitly, and a context from another store or a finished transaction is rejected. Keep
transactions short and do not await model calls, RPCs or tools inside one.

### Committed reads

A process that does not run SuperAgent can read committed state without opening a writer.
TypeScript uses `openSqliteDocumentReader(path)` with `listCommittedTimers(reader, scope)` or
`listCommittedEffects(reader, scope)`. Another language reads the SQLite table directly, read-only:

```sql
SELECT content FROM superagent_document_v1
 WHERE document_scope = 'superagent-effect' AND owner_id = :owner
```

Each `content` is one JSON `EffectRecord`. Filter on `scope.module` and `scope.workRef`. These
fields are the contract: `operationId`, `kind`, `target`, `input`, `control`, `scope`, `state`,
`attempts`, `uncertain`, `receipt`, `error`, `settledBy`, `createdAt` and `updatedAt`.
`test/effect-control.test.ts` pins this query. Never write to the table from outside SuperAgent.

### Offline migration between backends

Both adapters implement `SnapshotStore`, so SQLite and MySQL can exchange durable state offline:

```ts
import { readSnapshotFile, writeSnapshotFile } from '@superagent/core';

await writeSnapshotFile('superagent.snapshot.json', await source.snapshot());
const snapshot = await readSnapshotFile('superagent.snapshot.json');
await target.importSnapshot(snapshot); // empty target, or an exactly identical retry
```

The snapshot preserves every document's key, scope, id, owner, revision, content and timestamp,
plus format version, count and checksum. It rejects a different codec id, changed checksum or key,
and values that MySQL cannot store. Import is atomic, refuses a different non-empty target, and
never recomputes revisions. See [docs/migration.md](docs/migration.md) for quiescing, in-flight
leases, Outbox receipts, rollback and external boundaries.

## Quick start

```ts
import { SuperAgent } from '@superagent/core';
import { SqliteDocumentStore } from '@superagent/core/adapters/sqlite';

const store = new SqliteDocumentStore('/var/lib/superagent/state.db');
const scope = { module: 'demo', owner: 'owner', workRef: 'main' };
const agent = new SuperAgent({
  store,
  instanceId: 'host-1',
  scopes: [scope],
  definition: {
    instructions: (_scope, event) => 'Handle ' + event.eventId,
    policy: () => 'allow',
    runtime: () => ({ async run(input) { return { state: 'completed', reply: { recipient: 'owner', body: 'done' } }; } }),
  },
});

await agent.submit(scope, { eventId: 'evt-1', source: 'api', kind: 'message',
  occurredAt: Date.now(), payload: { instruction: 'do the work' } });
await agent.tick();
await agent.stop();
store.close();
```

A host that wants continuous operation calls `agent.start()` and `agent.stop()`, or drives
`agent.tick()` from its own scheduler.

### Failed Runs

By default every failed Run is tried up to five times, 5, 10, 15 and 20 seconds apart, and then its
events end as `failed`. Set `retry` on the definition when an event must outlive a long outage:

```ts
retry: { delayMs: attempts => Math.min(5_000 * 2 ** (attempts - 1), 30 * 60_000) },
```

- A Run that returns `failed` with `retryable: true` is tried again after `delayMs(attempts)`
  milliseconds, however often it failed before. `attempts` counts the tries so far, from 1.
- A Run that returns `failed` without `retryable: true` ends its events as `failed` at once.
- An error thrown by the runtime, or while the outcome is stored, counts as retryable.
- Control events keep their own rule. So does an error thrown before the runtime starts: with or
  without `retry`, the claim expires and the event is claimed again.

## Repository layout

```
src/                 core lifecycle and the SuperAgent facade
src/adapters/        SQLite (default) and MySQL (optional) DocumentStore, native decision executor
test/                core tests plus the shared store contract
acceptance/host.ts   standalone host: real Codex runtime, file Outbox, crash switches
acceptance/hoopoe/   P1 Hoopoe slice on disposable HC workers, with process-kill fault points
acceptance/ledger/   second effect consumer: a test-only ledger, not a Rook module
scripts/             acceptance and boundary checks
docs/                implementation status, migration procedure and boundaries
```

## Develop and verify

```sh
npm install
npm run typecheck
npm test                      # core tests; MySQL contract runs when SUPERAGENT_TEST_MYSQL_URL is set
npm run build
npm run boundary
npm run package:check         # packs, installs into a temp consumer, checks exports and blocks deep imports
npm run acceptance            # real Codex runtime suite, all cases
npm run acceptance:case -- A2 # one isolated case
node --import tsx scripts/anthropic-suite.ts --list
npm run acceptance:migration  # SQLite -> isolated test MySQL -> SQLite; uses a unique test database
npm run acceptance:ledger     # second effect consumer, in-process upstream
```

`SUPERAGENT_MYSQL_ADMIN_URL` selects the MySQL admin endpoint; without it the migration tries the
local default and the suite prints its result as BLOCKED if MySQL is unavailable. It never resets
or writes a non-test database: the database name is generated per run and dropped afterwards.

`npm run acceptance` needs the Codex CLI on `PATH` (or `SUPERAGENT_CODEX_BIN`). Each case creates
its own temporary workspace and SQLite file, drives the real runtime, and prints one PASS line.
The suite covers ingress ACK before Run completion, batching, mid-run ingress, periodic missed
recurrence, memory categories, deferred crash recovery and a controlled tool entry with an
independent upstream. Evidence is in `acceptance/evidence/`; the case mapping is
`docs/anthropic-acceptance.md`.

## Status and provenance

This directory is the canonical source of the standalone SuperAgent component in this repository.
It builds independently; consumers integrate through the public package entry and adapters.
The npm package remains private and is not published. The code was migrated from an earlier
standalone implementation checkpoint without importing application business code or configuration.
See [docs/implementation-status.md](docs/implementation-status.md) for verified scenarios and open work.
