import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Dev-only API target. Production builds are served by the FastAPI app.
const apiTarget = process.env.VITE_API_TARGET ?? 'http://127.0.0.1:8765';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { '/api': { target: apiTarget, changeOrigin: false } },
  },
  build: { outDir: 'dist', sourcemap: false },
});
