import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    rollupOptions: {
      output: {
        // 常用运行库独立缓存，更新业务页面时可复用。
        manualChunks: {
          runtime: ['react', 'react-dom/client', 'react-router-dom', '@tanstack/react-query', 'axios'],
        },
        // Tesseract 按语言名请求固定的文件名，版本哈希放在目录里。
        assetFileNames: asset => asset.names.includes('chi_sim.traineddata.gz')
          ? 'assets/ocr-[hash]/[name][extname]' : 'assets/[name]-[hash][extname]',
      },
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
})
