import { defineConfig } from 'vite';

// Standalone host build. Assets land in the Python package; base is relative so `chief-time serve` can mount it anywhere.
export default defineConfig({
  base: process.env.CHIEF_WEB_BASE ?? './',
  build: {
    outDir: '../src/chief_time/web_dist',
    emptyOutDir: true,
    manifest: true,
    rolldownOptions: { onwarn: (warning, warn) => warning.code === 'MODULE_LEVEL_DIRECTIVE' || warn(warning) },
  },
  server: { port: 4321, strictPort: true },
});
