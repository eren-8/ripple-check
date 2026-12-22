import react from '@vitejs/plugin-react';
import {defineConfig} from 'vite';

// The build goes into the Python package, so people who install Ripple do not need Node.
export default defineConfig({
  plugins: [react()],
  build: {outDir: process.env.RIPPLE_WEB_OUT ?? '../src/ripple_check/web', emptyOutDir: true, assetsInlineLimit: 0},
  server: {proxy: {'/api': 'http://localhost:8765'}},
});
