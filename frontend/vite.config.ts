import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'

const backendUrl = process.env.CONNECTORS_BACKEND_URL ?? 'http://127.0.0.1:8000'

const proxy = {
  '/api': { target: backendUrl, changeOrigin: true },
  '/docs': { target: backendUrl, changeOrigin: true },
  '/redoc': { target: backendUrl, changeOrigin: true },
  '/openapi.json': { target: backendUrl, changeOrigin: true },
  '/llms.txt': { target: backendUrl, changeOrigin: true },
  '/mcp': { target: backendUrl, changeOrigin: true },
  '^/[^/]+-integration(?:/.*)?': { target: backendUrl, changeOrigin: true },
}

export default defineConfig({
  plugins: [vue()],
  server: {
    proxy,
  },
  build: {
    outDir: '../backend/app/static',
    emptyOutDir: true,
  },
  test: {
    environment: 'jsdom',
  },
})
