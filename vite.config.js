import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': {
        target: process.env.LEGALSMART_API_TARGET || 'http://127.0.0.1:8000',
        configure: (proxy) => {
          proxy.on('error', (error, request) => {
            const path = request.url?.split(/[?#]/, 1)[0]
            const isAuthenticationPath = ['/api/auth/me', '/api/auth/login', '/api/auth/signup', '/api/auth/logout'].includes(path)
            const isPdfTranslationPath = path === '/api/translator/pdf' || path?.startsWith('/api/translator/jobs/')
            if (isAuthenticationPath || isPdfTranslationPath) {
              console.error(
                `[vite proxy] ${request.method} ${path} failed (${error.code || error.name || 'proxy error'})`,
              )
            }
          })
        },
      },
    },
  },
})
