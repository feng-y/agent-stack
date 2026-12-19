import assert from 'node:assert/strict';
import test from 'node:test';
import { fitWorkbenchWidths, panelWidthLimit, readWidthPreferences, WORKBENCH_CENTER_MIN } from '../src/host/workbenchLayout.ts';

const open = { navigation: true, details: true };
test('workbench reserves room for the conversation at the desktop boundary', () => {
  const preferred = readWidthPreferences('{"navigation":400,"details":500}');
  const actual = fitWorkbenchWidths(preferred, 980, open);
  assert.deepEqual(actual, { navigation: 180, details: 240 });
  assert.equal(980 - actual.navigation - actual.details, WORKBENCH_CENTER_MIN);
  assert.deepEqual(fitWorkbenchWidths(preferred, 2560, open), { navigation: 400, details: 500 });
});
test('last adjusted pane gets priority without changing preferred widths when folded', () => {
  const preferred = readWidthPreferences('{"navigation":360,"details":410,"priority":"navigation"}');
  assert.deepEqual(fitWorkbenchWidths(preferred, 1130, open), { navigation: 334, details: 236 });
  assert.deepEqual(fitWorkbenchWidths(preferred, 1130, { ...open, details: false }), { navigation: 360, details: 0 });
  assert.deepEqual(fitWorkbenchWidths(preferred, 1560, open), { navigation: 360, details: 410 });
});
test('invalid stored widths use sane defaults and oversized widths are clamped', () => {
  assert.deepEqual(readWidthPreferences('{bad'), { navigation: 248, details: 304, priority: 'details' });
  assert.deepEqual(readWidthPreferences('{"navigation":"300","details":900}'), { navigation: 248, details: 500, priority: 'details' });
  assert.equal(panelWidthLimit('details', 1100, 250), 290);
});
