import assert from 'node:assert/strict';
import test from 'node:test';
import { fitWorkbenchWidths, panelWidthLimit, readWidthPreferences, WORKBENCH_CENTER_MIN } from '../src/host/workbenchLayout.ts';

const open = { navigation: true, details: true };
test('workbench reserves room for the conversation at the desktop boundary', () => {
  const preferred = readWidthPreferences('{"navigation":400,"details":500}');
  const actual = fitWorkbenchWidths(preferred, 1016, open);
  assert.deepEqual(actual, { navigation: 220, details: 236 });
  assert.equal(1016 - actual.navigation - actual.details, WORKBENCH_CENTER_MIN);
  assert.deepEqual(fitWorkbenchWidths(preferred, 2560, open), { navigation: 400, details: 500 });
});
test('last adjusted pane gets priority without changing preferred widths when folded', () => {
  const preferred = readWidthPreferences('{"navigation":360,"details":410,"priority":"navigation"}');
  assert.deepEqual(fitWorkbenchWidths(preferred, 1130, open), { navigation: 334, details: 236 });
  assert.deepEqual(fitWorkbenchWidths(preferred, 1130, { ...open, details: false }), { navigation: 360, details: 0 });
  assert.deepEqual(fitWorkbenchWidths(preferred, 1560, open), { navigation: 360, details: 410 });
});
test('invalid stored widths use sane defaults and oversized widths are clamped', () => {
  assert.deepEqual(readWidthPreferences('{bad'), { navigation: 264, details: 344, priority: 'details' });
  assert.deepEqual(readWidthPreferences('{"navigation":"300","details":900}'), { navigation: 264, details: 500, priority: 'details' });
  assert.equal(panelWidthLimit('details', 1100, 250), 290);
});
