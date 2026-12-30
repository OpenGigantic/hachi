import { tanstackRouter } from '@tanstack/router-plugin/vite';
import react from '@vitejs/plugin-react';
import { defineConfig, loadEnv } from 'vite';

// https://vite.dev/config/
export default defineConfig(({ mode }) => {
  // Load HACHI_* (non-VITE) vars too so the dev proxy can read the token.
  const env = loadEnv(mode, process.cwd(), ['VITE_', 'HACHI_']);
  const gatewayTarget = env.HACHI_GATEWAY_PROXY_TARGET || 'http://127.0.0.1:8787';
  const gatewayToken = env.HACHI_GATEWAY_TOKEN || '';

  return {
    plugins: [
      // tanstackRouter MUST come before react
      tanstackRouter({
        target: 'react',
        autoCodeSplitting: true,
      }),
      react(),
    ],
    build: {
      rollupOptions: {
        output: {
          manualChunks(id) {
            if (!id.includes('node_modules')) return undefined;
            if (
              id.includes('/node_modules/react/') ||
              id.includes('/node_modules/react-dom/') ||
              id.includes('/node_modules/scheduler/')
            ) {
              return 'vendor-react';
            }
            if (
              id.includes('/node_modules/@tanstack/react-router/') ||
              id.includes('/node_modules/@tanstack/router-core/') ||
              id.includes('/node_modules/@tanstack/history/')
            ) {
              return 'vendor-router';
            }
            return undefined;
          },
        },
      },
    },
    server: {
      port: 5173,
      proxy: {
        // Proxy REST + SSE to the gateway, stripping the /api prefix and
        // injecting the bearer token so the browser never holds it. SSE works
        // because we never buffer the streamed body.
        '/api': {
          target: gatewayTarget,
          changeOrigin: true,
          ws: true,
          rewrite: (path) => path.replace(/^\/api/, ''),
          configure: (proxy) => {
            proxy.on('proxyReq', (proxyReq) => {
              if (gatewayToken) {
                proxyReq.setHeader('Authorization', `Bearer ${gatewayToken}`);
              }
            });
            // Answer 502 when the gateway is down, as nginx does, so the app
            // shows "reconnecting" instead of Vite's bare 500 (BB-263).
            proxy.on('error', (_err, _req, res) => {
              if ('writeHead' in res && !res.headersSent) {
                res.writeHead(502, { 'Content-Type': 'text/plain' }).end();
              }
            });
          },
        },
      },
    },
    test: {
      environment: 'jsdom',
      setupFiles: ['./tests/setup.ts'],
    },
  };
});
