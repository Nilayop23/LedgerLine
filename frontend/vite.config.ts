import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Dev server proxies the API to the FastAPI process; in production the API
// serves the built files from the same origin, so there is nothing to proxy.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: Object.fromEntries(
      ['/accounts', '/transfers', '/holds', '/audit', '/metrics', '/health', '/demo']
        .map((p) => [p, { target: 'http://127.0.0.1:8000', changeOrigin: true }])
    ),
  },
  build: { outDir: 'dist', sourcemap: false },
});
