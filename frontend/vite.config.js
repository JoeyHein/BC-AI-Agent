import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { resolve } from 'path'

function customerPortalSpaFallback() {
  const rewrite = (req, _res, next) => {
    const url = req.url || ''
    if (url === '/portal' || url.startsWith('/portal?') || url.startsWith('/portal/')) {
      req.url = '/customer.html'
    }
    next()
  }
  return {
    name: 'customer-portal-spa-fallback',
    configureServer(server) {
      server.middlewares.use(rewrite)
    },
    configurePreviewServer(server) {
      server.middlewares.use(rewrite)
    },
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), customerPortalSpaFallback()],
  resolve: {
    alias: {
      'door-renderer': resolve(__dirname, '../packages/door-renderer/src/index.js'),
    },
  },
  build: {
    rollupOptions: {
      input: {
        main: resolve(__dirname, 'index.html'),
        customer: resolve(__dirname, 'customer.html'),
        partfinder: resolve(__dirname, 'partfinder.html'),
      },
    },
  },
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true
      }
    }
  }
})
