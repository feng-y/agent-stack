import { createHash, randomUUID } from 'node:crypto';
import { readFile, rename, rm, writeFile } from 'node:fs/promises';
import { SuperAgentError } from './errors.js';
import type { DocumentStore } from './ports.js';

export const SNAPSHOT_FORMAT = 'superagent-documents';
export const SNAPSHOT_VERSION = 1;
/** MySQL VARCHAR(100) for scope and VARCHAR(255) for id and owner. */
const MAX_SCOPE = 100;
const MAX_ID = 255;
// LONGTEXT type ceiling. A single mysql2 round-trip also needs max_allowed_packet raised; that is operator config.
const MAX_CONTENT_BYTES = 4_294_967_295;
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

export type SnapshotDocument = {
  key: string;
  scope: string;
  id: string;
  ownerId: string;
  revision: number;
  content: string;
  updatedAt: number;
};

export type DocumentSnapshot = {
  format: typeof SNAPSHOT_FORMAT;
  version: typeof SNAPSHOT_VERSION;
  codec: string;
  count: number;
  checksum: string;
  documents: SnapshotDocument[];
};

export type SnapshotImportResult = { inserted: number; skipped: number };

/** A store that can participate in offline, backend-neutral migration. */
export interface SnapshotStore extends DocumentStore {
  snapshot(): Promise<DocumentSnapshot>;
  importSnapshot(snapshot: DocumentSnapshot): Promise<SnapshotImportResult>;
}

export const documentKey = (scope: string, id: string, owner: string) =>
  createHash('sha256').update(scope + '\0' + id + '\0' + owner).digest('hex');

function snapshotError(code: string, reason: string): SuperAgentError {
  return new SuperAgentError(400, code, undefined, { cause: new Error(reason) });
}

const characterLength = (value: string) => [...value].length;

/** Validates limits every target backend must accept, including MySQL VARCHAR and LONGTEXT. */
const isLoneSurrogate = (value: string) => LONE_SURROGATE.test(value);

function checkDocument(document: SnapshotDocument): void {
  if (!document || typeof document !== 'object') throw snapshotError('invalid_snapshot', 'document must be an object');
  if (typeof document.key !== 'string' || !/^[a-f0-9]{64}$/.test(document.key)) {
    throw snapshotError('invalid_snapshot', 'document key must be 64 lowercase hex characters');
  }
  for (const [field, value, max] of [
    ['scope', document.scope, MAX_SCOPE], ['id', document.id, MAX_ID], ['ownerId', document.ownerId, MAX_ID],
  ] as const) {
    if (typeof value !== 'string' || !value) throw snapshotError('invalid_snapshot', field + ' must be a non-empty string');
    if (characterLength(value) > max) throw snapshotError('invalid_snapshot', field + ' exceeds ' + max + ' characters');
    if (isLoneSurrogate(value)) throw snapshotError('invalid_snapshot', field + ' is not valid UTF-8');
  }
  if (document.key !== documentKey(document.scope, document.id, document.ownerId)) {
    throw snapshotError('invalid_snapshot', 'document key does not match scope, id and owner');
  }
  if (!Number.isSafeInteger(document.revision) || document.revision < 1) {
    throw snapshotError('invalid_snapshot', 'revision must be a positive safe integer');
  }
  if (!Number.isSafeInteger(document.updatedAt) || document.updatedAt < 0) {
    throw snapshotError('invalid_snapshot', 'updatedAt must be a non-negative safe integer');
  }
  if (typeof document.content !== 'string') throw snapshotError('invalid_snapshot', 'content must be a string');
  if (LONE_SURROGATE.test(document.content)) throw snapshotError('invalid_snapshot', 'content is not valid UTF-8');
  if (Buffer.byteLength(document.content, 'utf8') > MAX_CONTENT_BYTES) {
    throw snapshotError('invalid_snapshot', 'content exceeds the MySQL LONGTEXT limit');
  }
}

// Code-unit order, not localeCompare: the checksum must verify identically on hosts with different locales.
const compareKeys = (left: SnapshotDocument, right: SnapshotDocument) =>
  (left.key ?? '') < (right.key ?? '') ? -1 : (left.key ?? '') > (right.key ?? '') ? 1 : 0;

function sortedDocuments(documents: SnapshotDocument[]): SnapshotDocument[] {
  return [...documents].sort(compareKeys);
}

export function snapshotChecksum(codec: string, documents: SnapshotDocument[]): string {
  return createHash('sha256')
    .update(JSON.stringify([SNAPSHOT_VERSION, codec, sortedDocuments(documents)]))
    .digest('hex');
}

/** Builds and validates a snapshot from raw stored rows. */
export function buildSnapshot(codec: string, documents: SnapshotDocument[]): DocumentSnapshot {
  if (!codec) throw snapshotError('invalid_snapshot', 'codec id is required');
  const sorted = sortedDocuments(documents);
  const keys = new Set<string>();
  for (const document of sorted) {
    checkDocument(document);
    if (keys.has(document.key)) throw snapshotError('invalid_snapshot', 'duplicate document key');
    keys.add(document.key);
  }
  return {
    format: SNAPSHOT_FORMAT,
    version: SNAPSHOT_VERSION,
    codec,
    count: sorted.length,
    checksum: snapshotChecksum(codec, sorted),
    documents: sorted,
  };
}

/** Verifies integrity and returns the validated documents. Import writes these, never the input array. */
export function verifySnapshot(snapshot: DocumentSnapshot, codec: string): SnapshotDocument[] {
  if (!snapshot || typeof snapshot !== 'object') throw snapshotError('invalid_snapshot', 'snapshot must be an object');
  if (snapshot.format !== SNAPSHOT_FORMAT || snapshot.version !== SNAPSHOT_VERSION) {
    throw snapshotError('invalid_snapshot', 'unsupported snapshot format or version');
  }
  if (typeof snapshot.codec !== 'string' || !snapshot.codec) throw snapshotError('invalid_snapshot', 'codec id is missing');
  if (snapshot.codec !== codec) {
    throw new SuperAgentError(409, 'snapshot_codec_mismatch', undefined,
      { cause: new Error('snapshot codec ' + snapshot.codec + ' does not match target codec ' + codec) });
  }
  if (!Array.isArray(snapshot.documents)) throw snapshotError('invalid_snapshot', 'documents must be an array');
  if (snapshot.count !== snapshot.documents.length) throw snapshotError('invalid_snapshot', 'count does not match documents');
  const keys = new Set<string>();
  for (const document of snapshot.documents) {
    checkDocument(document);
    if (keys.has(document.key)) throw snapshotError('invalid_snapshot', 'duplicate document key');
    keys.add(document.key);
  }
  if (snapshot.checksum !== snapshotChecksum(codec, snapshot.documents)) {
    throw snapshotError('invalid_snapshot', 'checksum does not match documents');
  }
  return sortedDocuments(snapshot.documents);
}

export function sameDocuments(left: SnapshotDocument[], right: SnapshotDocument[]): boolean {
  if (left.length !== right.length) return false;
  const a = sortedDocuments(left);
  const b = sortedDocuments(right);
  return a.every((document, index) => {
    const other = b[index]!;
    return document.key === other.key && document.scope === other.scope && document.id === other.id &&
      document.ownerId === other.ownerId && document.revision === other.revision &&
      document.content === other.content && document.updatedAt === other.updatedAt;
  });
}

/** Writes the snapshot through a temp file and rename, so readers never see a partial file. */
export async function writeSnapshotFile(path: string, snapshot: DocumentSnapshot): Promise<void> {
  const temp = path + '.tmp-' + process.pid + '-' + randomUUID();
  try {
    await writeFile(temp, JSON.stringify(snapshot, null, 2) + '\n', 'utf8');
    await rename(temp, path);
  } catch (error) {
    await rm(temp, { force: true });
    throw error;
  }
}

export async function readSnapshotFile(path: string): Promise<DocumentSnapshot> {
  const text = await readFile(path, 'utf8');
  try {
    return JSON.parse(text) as DocumentSnapshot;
  } catch (error) {
    throw new SuperAgentError(400, 'invalid_snapshot', undefined, { cause: error });
  }
}
