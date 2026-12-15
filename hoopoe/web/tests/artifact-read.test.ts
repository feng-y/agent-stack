import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFor } from '../src/features/artifacts/readGuard.ts';

test('a read response is shown only for the version that requested it', () => {
  const v1 = { key: 'a:v1', value: { content: '# v1' } };
  assert.equal(readFor(v1, 'a:v1'), v1.value);
  assert.equal(readFor(v1, 'a:v2'), null, 'a late v1 response never paints the v2 card');
  assert.equal(readFor(null, 'a:v1'), null);
});
