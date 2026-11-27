import { defineConfig } from 'astro/config';
import preact from '@astrojs/preact';
import tailwindcss from '@tailwindcss/vite';

// Static bundle: FastAPI serves `dist/` from the same process as the API, so
// every request below stays same-origin.  The dev server proxies /api instead.
const BACKEND = process.env.PI_STATS_ORIGIN ?? 'http://127.0.0.1:8000';

export default defineConfig({
  output: 'static',
  // Every interactive region is a Preact island written in TSX; the page shell
  // itself stays server-rendered HTML.
  integrations: [preact()],
  build: { format: 'file' },
  trailingSlash: 'never',
  vite: {
    plugins: [tailwindcss()],
    server: {
      proxy: {
        '/api': { target: BACKEND, changeOrigin: true },
      },
    },
    build: {
      target: 'es2022',
      chunkSizeWarningLimit: 1400,
    },
  },
});
