import react from '@vitejs/plugin-react'
import { loadEnv } from 'vite'
import { defineConfig } from 'vitest/config'

/**
 * URL de la API para el proxy de desarrollo. Se lee del .env de la raíz del repositorio (el mismo
 * que usa el backend): ISO_API_URL, o si no está http://ISO_API_HOST:ISO_API_PORT. Una variable
 * exportada en la terminal tiene prioridad sobre el archivo.
 */
function apiTarget(mode: string): string {
  const env = { ...loadEnv(mode, '..', 'ISO_'), ...process.env }
  if (env.ISO_API_URL) return env.ISO_API_URL.replace(/\/$/, '')
  return `http://${env.ISO_API_HOST || '127.0.0.1'}:${env.ISO_API_PORT || '8000'}`
}

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  build: {
    // Herramienta local: MUI ocupa la mayor parte del paquete principal; Cytoscape va aparte.
    chunkSizeWarningLimit: 800,
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': { target: apiTarget(mode), changeOrigin: false },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    testTimeout: 15000, // por encima del asyncUtilTimeout de setup.ts
  },
}))
