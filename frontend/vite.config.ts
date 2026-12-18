import { execSync } from 'node:child_process'
import { readFileSync, rmSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import { buildDemoStory } from './demoStory'

const IS_NATIVE_BUILD = process.env.VITE_NATIVE_BUILD === '1'

// On native Capacitor builds (VITE_NATIVE_BUILD=1), drop web/operator-only
// public assets from the emitted dist directory so the IPA doesn't ship and
// codesign unreachable files (web service worker, robots.txt, agent avatars).
function pruneNativePublicAssets(): Plugin {
  let outDir = 'dist'
  return {
    name: 'prune-native-public-assets',
    apply: 'build',
    configResolved(cfg) {
      outDir = resolve(cfg.root, cfg.build.outDir)
    },
    closeBundle() {
      if (!IS_NATIVE_BUILD) return
      for (const rel of ['sw.js', 'robots.txt', 'agent-avatars']) {
        rmSync(resolve(outDir, rel), { recursive: true, force: true })
      }
    },
  }
}

// Preload the primary Latin variable mono & sans-body fonts so the browser
// fetches both in parallel with index.css / index.js instead of waiting for
// CSS + React mount (cutting above-the-fold H1 & prose font-swap RTT).
function preloadCriticalFont(): Plugin {
  return {
    name: 'preload-critical-font',
    enforce: 'post',
    transformIndexHtml(html, ctx) {
      if (!ctx.bundle) return html
      const keys = Object.keys(ctx.bundle)
      const critical = [
        keys.find((k) => k.startsWith('assets/geist-mono-latin-wght-normal-') && k.endsWith('.woff2')),
        keys.find((k) => k.startsWith('assets/geist-latin-wght-normal-') && k.endsWith('.woff2')),
      ].filter((k): k is string => Boolean(k))
      if (!critical.length) return html
      return critical.map((font) => ({
        tag: 'link',
        attrs: {
          rel: 'preload',
          as: 'font',
          type: 'font/woff2',
          href: `/${font}`,
          crossorigin: '',
        },
        injectTo: 'head' as const,
      }))
    },
  }
}

// What a support report says it was sent from (HUD-68). The version is
// package.json's; the commit is the checkout's when there is one. The web
// image is built in Docker without .git, so there it is empty and the page
// asks /health for the deploy's commit instead (lib/support.ts).
const pkg = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')) as { version?: string }
function gitCommit(): string {
  try {
    return execSync('git rev-parse --short=12 HEAD', { stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim()
  } catch {
    return ''
  }
}

export default defineConfig({
  plugins: [react(), preloadCriticalFont(), pruneNativePublicAssets()],
  resolve: {
    alias: {
      // Replace the 321 kB posthog-js runtime with our ~2 kB first-party
      // /ingest/capture/ transport while preserving the exact PostHog subset
      // and existing esbuild test harnesses.
      'posthog-js': fileURLToPath(new URL('./src/lib/posthogLite.ts', import.meta.url)),
    },
  },
  define: {
    __APP_VERSION__: JSON.stringify(pkg.version ?? ''),
    __APP_COMMIT__: JSON.stringify(gitCommit()),
    // The landing visuals' numbers, from the demo's fixtures (HUD-123,
    // src/pages/landing/demoStory.ts). Native builds skip the marketing
    // landing page so the demo fixture is never baked into the IPA.
    __DEMO_STORY__: IS_NATIVE_BUILD
      ? 'null'
      : JSON.stringify(buildDemoStory(new URL('../backend/data/demo/', import.meta.url))),
  },
  build: {
    // Never base64-inline font subsets or small assets into the render-blocking CSS.
    assetsInlineLimit: 0,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return
          if (id.includes('node_modules/@tiptap/') || id.includes('node_modules/prosemirror') || id.includes('node_modules/tiptap-markdown')) {
            return 'vendor-tiptap'
          }
          if (id.includes('node_modules/react-dom/') || id.includes('node_modules/react/') || id.includes('node_modules/react-router')) {
            return 'vendor-react'
          }
          if (id.includes('node_modules/@tanstack/')) return 'vendor-tanstack'
          if (id.includes('node_modules/recharts/') || id.includes('node_modules/d3-') || id.includes('node_modules/lodash')) {
            return 'vendor-charts'
          }
          if (id.includes('node_modules/leaflet/') || id.includes('node_modules/react-leaflet/')) {
            return 'vendor-maps'
          }
          if (id.includes('node_modules/html5-qrcode/')) return 'vendor-qrcode'
          if (id.includes('node_modules/posthog-js/')) return 'vendor-analytics'
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      '/wiki-images': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
