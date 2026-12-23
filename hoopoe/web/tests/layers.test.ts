import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import test from 'node:test';
import { closeTab, openTab, readTabs, TAB_LIMIT, writeTabs } from '../src/host/store/browser.ts';

const host = new URL('../src/host/', import.meta.url);
const files = (folder: string) => readdirSync(new URL(folder, host)).filter(f => /\.tsx?$/.test(f)).map(f => [folder + f, readFileSync(new URL(folder + f, host), 'utf8')] as const);
const runtimeImports = (source: string) => [...source.matchAll(/^import (?!type )[\s\S]*?from '([^']+)'/gm)].map(m => m[1]!);
const reaches = (list: readonly (readonly [string, string])[], banned: RegExp) =>
  list.flatMap(([name, source]) => runtimeImports(source).filter(path => banned.test(path)).map(path => `${name} -> ${path}`));

test('views only draw: no requests, no browser storage, no raw Core types', () => {
  const views = files('view/');
  assert.ok(views.length > 3);
  assert.deepEqual(reaches(views, /api\/|useRead|store\//), []);
  assert.deepEqual(views.filter(([, s]) => /localStorage|sessionStorage|fetch\(|api\/types/.test(s)).map(([n]) => n), []);
});

test('models are plain functions of what they are given', () => {
  assert.deepEqual(reaches(files('model/'), /^react|api\/http|useRead|store\//), []);
  assert.deepEqual(files('model/').filter(([, s]) => /localStorage|sessionStorage|window\.|document\.|fetch\(/.test(s)).map(([n]) => n), []);
});

test('browser storage has one door, and no task data goes through it', () => {
  const others = [...files(''), ...files('view/'), ...files('model/')];
  assert.deepEqual(others.filter(([, s]) => /localStorage/.test(s)).map(([n]) => n), []);
  assert.deepEqual(files('store/').filter(([, s]) => /api\/|model\//.test(s)).map(([n]) => n), []);
});

test('open tabs survive a reload, stay few, and closing one lands on its neighbour', () => {
  const kept = new Map<string, string>();
  const store = { get: (k: string) => kept.get(k) ?? null, set: (k: string, v: string) => void kept.set(k, v), remove: (k: string) => void kept.delete(k) };
  assert.deepEqual(readTabs(store, 'local'), []);
  let tabs: string[] = [];
  for (let i = 0; i < TAB_LIMIT + 2; i++) tabs = openTab(tabs, 't' + i);
  assert.deepEqual([tabs.length, tabs[0]], [TAB_LIMIT, 't2']);
  assert.equal(openTab(tabs, 't4'), tabs);
  writeTabs(store, 'local', tabs);
  assert.deepEqual([readTabs(store, 'local'), readTabs(store, 'other')], [tabs, []]);
  assert.deepEqual(closeTab(['a', 'b', 'c'], 'b'), { tabs: ['a', 'c'], next: 'a' });
  assert.deepEqual([closeTab(['a', 'b'], 'a').next, closeTab(['a'], 'a').next], ['b', null]);
  kept.set([...kept.keys()][0]!, '{bad');
  assert.deepEqual(readTabs(store, 'local'), []);
});
