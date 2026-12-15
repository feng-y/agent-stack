# Chief Time Web dependencies

All versions are exact and locked in `package-lock.json`. Install with `npm ci` on Node 22.18 or later. Licenses were read from each installed `node_modules/<name>/package.json`.

| Package | Version | Kind | License | Source |
| --- | --- | --- | --- | --- |
| react | 19.3.1 | runtime | MIT | https://github.com/react/react |
| react-dom | 19.3.1 | runtime | MIT | https://github.com/react/react |
| react-markdown | 10.1.0 | runtime | MIT | https://github.com/remarkjs/react-markdown |
| remark-gfm | 4.0.1 | runtime | MIT | https://github.com/remarkjs/remark-gfm |
| lucide-react | 1.73.0 | runtime | ISC | https://github.com/lucide-icons/lucide |
| vite | 8.3.8 | build | MIT | https://github.com/vitejs/vite |
| typescript | 5.9.3 | build | Apache-2.0 | https://github.com/microsoft/TypeScript |
| @types/react | 19.3.0 | build | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/react-dom | 19.3.0 | build | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| @types/node | 22.20.5 | build | MIT | https://github.com/DefinitelyTyped/DefinitelyTyped |
| playwright-core | 1.60.0 | test | Apache-2.0 | https://github.com/microsoft/playwright |

Transitive runtime packages are MIT (104) and ISC (2). Transitive build packages add Apache-2.0, BSD-3-Clause, 0BSD and MPL-2.0; the MPL-2.0 packages are the `lightningcss` binaries that Vite runs at build time. None of them ship in the bundle.

The versions of react, react-dom, typescript, vite, the React type packages, lucide-react, react-markdown, remark-gfm and playwright-core match the Rook reference checkout 19fed4e. No `@vitejs/plugin-react` is used, because Vite 8 transforms JSX itself, as Rook does. Tests run on `node --test` with Node's built-in type stripping, so there is no test-runner or DOM-emulation dependency.

No Rook source code, component, icon, document, configuration, brand or asset was copied. From the Rook reference checkout 19fed4e the module takes only CSS custom property names (`--text`, `--surface`, `--accent`, `--record-*`, `--view-tab-height` and so on), which it reads as the host interface, and the numeric type and spacing scale (11/12/13/16 px text, 4 px spacing steps, 40 px tabs, 35 px rows). Every line of CSS and TSX here was written for this package. The fallback colors are this package's own values.
