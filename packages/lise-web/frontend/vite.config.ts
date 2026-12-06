import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Dev-only API target and mock flag. Production builds are served by FastAPI.
const apiTarget = process.env.VITE_API_TARGET ?? 'http://127.0.0.1:8765';

export default defineConfig({
  plugins: [react()],
  define: { __LISE_MOCKS__: JSON.stringify(process.env.VITE_USE_MOCKS === '1') },
  server: {
    port: 5173,
    proxy: { '/api': { target: apiTarget, changeOrigin: false } },
  },
  build: { outDir: 'dist', sourcemap: false },
});
