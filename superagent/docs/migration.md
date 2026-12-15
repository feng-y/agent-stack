# Offline backend migration

SuperAgent stores all durable component state as documents in one table, `superagent_document_v1`.
A migration copies exactly those documents; it does not read application business tables.

## Snapshot format

```json
{
  "format": "superagent-documents",
  "version": 1,
  "codec": "json",
  "count": 42,
  "checksum": "<sha256>",
  "documents": [
    { "key": "<sha256>", "scope": "module/owner/work", "id": "...", "ownerId": "...",
      "revision": 7, "content": "<codec text>", "updatedAt": 1765000000000 }
  ]
}
```

- `key` must equal `sha256(scope + "\0" + id + "\0" + ownerId)`.
- `checksum` is sha256 over the version, codec id and documents sorted by key.
- `count` must equal the number of documents.
- `revision` and `updatedAt` are copied, never recomputed.
- The importer writes the stored `content` unchanged. It never decrypts and re-encrypts.

`src/snapshot.ts` exposes `snapshot()`, `importSnapshot()`, `writeSnapshotFile()` and
`readSnapshotFile()`. Both `SqliteDocumentStore` and `MysqlDocumentStore` implement
`SnapshotStore`.

## Compatibility conditions

| Condition | Rule |
| --- | --- |
| Codec | Source and target must report the same `codec` id. A different id is rejected with `snapshot_codec_mismatch`. |
| Key derivation | Fixed above and validated per document. |
| MySQL lengths | scope <= 100 characters, id/owner <= 255 characters, content <= 4 GiB, and every string is valid UTF-8 (no lone surrogates). Violations are rejected before any write, including on SQLite targets. A single mysql2 round-trip also requires `max_allowed_packet` above the largest document. |
| Snapshot version | Only `superagent-documents` version 1 is accepted. |

A custom codec must therefore be deterministic enough for its stored content to remain readable by
the target and must use the same id on both stores. Changing codec is a separate application-level
re-encryption, not an import option.

## Import rules

- Empty target: all documents are inserted in one transaction.
- Target exactly equal to the snapshot: retry succeeds with `{ inserted: 0, skipped: count }`.
- Any other non-empty target: `snapshot_target_conflict`; nothing is overwritten.
- Invalid checksum, count, key, codec or length: rejected before the transaction; no partial rows.
- An insert failure inside the transaction rolls the whole import back.

`MysqlDocumentStore.importSnapshot()` locks existing rows `FOR UPDATE` inside the import
transaction. `SqliteDocumentStore` uses one `BEGIN IMMEDIATE` transaction.

## Procedure

1. **Quiesce the source writer.** Stop `agent.start()` and all host ticks. Do not snapshot while a
   writer is committing.
2. **Settle or record in-flight work.** Running work may finish, or the host may be stopped and its
   claim/run lease allowed to expire. A snapshot may contain claimed events, retry events, pending
   timers, deferred approvals and unconfirmed Outbox messages; the target recovers them with the
   normal rules below.
3. **Export.** `writeSnapshotFile(path, await source.snapshot())`. Keep the file private; it contains
   business payloads and possibly encrypted content.
4. **Verify.** `verifySnapshot(await readSnapshotFile(path), codec)` and compare count/checksum.
5. **Import into an empty target.** Import retries are safe only while the target is unchanged.
6. **Start exactly one writer on the target.** Leave the source stopped. Never run both against
   independent copies of the same work.
7. **Verify recovery.** Check event, timer, approval and Outbox state before accepting new work.

## Recovery semantics after import

| State | Behaviour on target |
| --- | --- |
| Completed event / Run | Stays done; no replay. |
| Claimed event with live lease | Not claimed again until the lease expires. |
| Claimed event with expired lease | Reclaimed once; the new run resumes the same event id. |
| Retry event | Retried under the stored attempt/backoff rules. |
| Pending timer | Delivered on the next tick if due; occurrence id is unchanged. |
| Deferred approval | Still waiting; answer and permission recheck happen on the target. |
| Outbox `sent` | Not resent. |
| Outbox `unconfirmed` | Reconciled through the transport `status`; resent only when the transport says it is unknown. |

## Rollback

The target may have accepted new writes. To return to the previous backend:

1. Stop the target writer.
2. Export the latest target snapshot.
3. Import it into a **fresh** database of the previous backend or a new instance.
4. Start one writer there.

Do not restart the old database directly: it lacks writes made on the target and would resume
from stale leases and state.

## External dependencies

The snapshot covers durable SuperAgent documents only. Native runtime sessions, workspace files,
credentials, transport-side receipts and other application data are outside it. The Outbox
reconciliation after migration still depends on the real transport's `status` answer; a lost
external receipt is handled by the same uncertain-receipt rule, not by the snapshot.

## Test safety

The migration acceptance creates one uniquely named MySQL database, imports only into it, and drops
it at the end. It never resets a shared or business database. Snapshots, databases and credentials
must not be committed; the evidence log contains only scenario results.
