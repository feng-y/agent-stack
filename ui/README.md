# UI

What the pages of Bots and Workflow share, in Rook's stack: React 19, TypeScript, lucide-react and plain CSS.

- `host.ts`: what a page asks of the product around it: `Call`, `Keep` and `RuntimeOption`.
- `rail.tsx`: the first-level entries.
- `side-handle.tsx`: the draggable edge of a page's side column. One width for every page.
- `controls.css`: how choices look everywhere; the host loads it once.
- `use-read.ts`: read now and at an interval.
- `app.css`: layout and controls, all under `.ui-app`. Colours come from Rook's token names (`--text`, `--surface`, `--border`, ...) with fallbacks.

A page never fetches, never reads the address bar and never touches browser storage by itself. Its host passes these in, and
also draws messages, so each product keeps its own message component.

These folders have no packages of their own. The host's bundler resolves `react` and `lucide-react` from the host; see
`resolve.dedupe` in [`hoopoe/web/vite.config.ts`](../hoopoe/web/vite.config.ts) and `paths` in its `tsconfig.json`.
