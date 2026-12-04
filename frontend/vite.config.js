import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url))
    }
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:7688',
        changeOrigin: true
      }
    }
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // v58 / T2.8：原来 1500 只是把警告线提高盖住问题。降到 700
    // 让入口体积回归真正可见，同时把低频重库拆成独立 chunk。
    chunkSizeWarningLimit: 700,
    // v58：关掉自动 modulepreload —— 否则 Vite 会把 5.5MB 的
    // report-vendor 写进 index.html 的 <link rel=modulepreload>，
    // 每次启动照样下载，分包等于白做。报表点开时按需加载即可。
    modulePreload: false,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          // 报表专用：markdown-it / highlight.js / mermaid
          if (/markdown-it|highlight\.js|mermaid/.test(id)) return 'report-vendor'
          // 图表库：echarts 相关
          if (/echarts|zrender/.test(id)) return 'charts-vendor'
          return undefined
        }
      }
    }
  }
})
