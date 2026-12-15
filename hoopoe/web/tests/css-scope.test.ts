import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

// Returns every selector in the stylesheet that is not scoped under [data-chief-time].
function unscoped(css: string): string[] {
  const preludes = [...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{/g)].map(m => m[1]!.trim()).filter(p => !p.startsWith('@'));
  const selectors = preludes.flatMap(p => {
    const parts: string[] = [];
    let depth = 0;
    let start = 0;
    for (let i = 0; i < p.length; i++) {
      if (p[i] === '(') depth++;
      else if (p[i] === ')') depth--;
      else if (p[i] === ',' && depth === 0) {
        parts.push(p.slice(start, i));
        start = i + 1;
      }
    }
    return [...parts, p.slice(start)].map(s => s.trim());
  });
  // Keyframe steps are not selectors.
  return selectors.filter(s => !s.startsWith('[data-chief-time]') && !/^(from|to|\d+(\.\d+)?%)$/.test(s));
}

test('the checker flags global selectors', () => {
  assert.deepEqual(unscoped('body { margin: 0 } [data-chief-time] :is(a, b) { color: red } @media (x) { button, [data-chief-time] p { } }'), ['body', 'button']);
});

test('every module CSS selector is scoped under [data-chief-time]', () => {
  const css = readFileSync(new URL('../src/module/chief-module.css', import.meta.url), 'utf8');
  assert.deepEqual(unscoped(css), []);
});
