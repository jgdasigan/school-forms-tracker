import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5174,
    strictPort: true,
    proxy: { '/api': loadEnv(mode, '.', 'SMART_DEV_').SMART_DEV_API_URL || 'http://127.0.0.1:8000' },
  },
}))
