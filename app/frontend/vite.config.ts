import {defineConfig} from 'vitest/config';
import type {Plugin} from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import path from 'path';
import {readFileSync} from 'node:fs';
import {thirdPartyLicenses} from './scripts/third_party_licenses.mjs';

// Preview must exercise the same policy as Cloudflare, including on deep links.
const previewHeaders = Object.fromEntries(
  readFileSync(path.resolve(import.meta.dirname, 'public/_headers'), 'utf8')
    .split('\n/*\n')[1]
    .trim()
    .split('\n')
    .map(line => {
      const separator = line.indexOf(':');
      return [
        line.slice(0, separator).trim(),
        line.slice(separator + 1).trim(),
      ];
    }),
);
const previewApi = process.env.VITE_API_BASE_URL;
if (previewApi && /^http:\/\/127\.0\.0\.1:\d+$/.test(previewApi)) {
  previewHeaders['Content-Security-Policy'] = previewHeaders[
    'Content-Security-Policy'
  ].replace('connect-src', `connect-src ${previewApi}`);
}

// The app calls the API as soon as it mounts. On a phone, opening that
// connection while the scripts download saves several round trips.
function preconnectApi(): Plugin {
  let api = '';
  return {
    name: 'preconnect-api',
    configResolved(config) {
      api = config.env.VITE_API_BASE_URL || '';
    },
    transformIndexHtml() {
      if (!/^https?:\/\//.test(api)) return [];
      return [
        {
          tag: 'link',
          attrs: {
            rel: 'preconnect',
            href: new URL(api).origin,
            crossorigin: 'anonymous',
          },
          injectTo: 'head-prepend',
        },
      ];
    },
  };
}

export default defineConfig({
  preview: {headers: previewHeaders},
  plugins: [
    react(),
    tailwindcss(),
    thirdPartyLicenses({root: import.meta.dirname}),
    preconnectApi(),
  ],
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
    },
  },
  build: {
    // The production font-src policy permits local files, never data URLs.
    assetsInlineLimit: filePath =>
      /\.(?:woff2?|ttf|otf)$/i.test(filePath) ? false : undefined,
    manifest: true,
    outDir: process.env.COSCI_FRONTEND_DIST || 'dist',
    rollupOptions: {
      output: {
        // React changes far less often than app code; a separate chunk keeps
        // its immutable cache entry across deploys.
        manualChunks(id) {
          if (
            /[\\/]node_modules[\\/](react|react-dom|scheduler|react-router|react-router-dom)[\\/]/.test(
              id,
            )
          ) {
            return 'react';
          }
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    // One jsdom per worker instead of one per file; files stay isolated.
    pool: 'vmThreads',
    setupFiles: ['./src/test_setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    coverage: {
      provider: 'v8',
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        '**/*.test.*',
        '**/*.spec.*',
        '**/__tests__/**',
        '**/*_test_helpers.*',
        '**/*_test_support.*',
        'src/test_setup.ts',
        'src/shared/api/testing.ts',
        'src/shared/testing/**',
      ],
      reporter: ['text', 'json-summary'],
    },
    server: {
      // material-color-utilities ships extensionless ESM imports that Vitest's
      // default externalizer cannot resolve; inline it so it is bundled.
      deps: {inline: ['@material/material-color-utilities']},
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {target: 'http://localhost:8008', changeOrigin: true},
      '/status': {target: 'http://localhost:8008', changeOrigin: true},
      '/health': {target: 'http://localhost:8008', changeOrigin: true},
    },
  },
});
