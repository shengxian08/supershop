import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    strictPort: true,
    proxy: Object.fromEntries(
      ['/agent', '/health', '/metrics', '/demo'].map((path) => [
        path,
        { target: 'http://127.0.0.1:8002', changeOrigin: false },
      ]),
    ),
  },
  build: { sourcemap: false },
})
