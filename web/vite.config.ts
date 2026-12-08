import tailwindcss from '@tailwindcss/postcss';
import vinext from 'vinext';
import { defineConfig } from 'vite';
import { previewPlugin } from './dev/preview-plugin';
const preview = process.env.WORKBENCH_UI_PREVIEW === '1';
export default defineConfig({
  cacheDir: process.env.WORKBENCH_VITE_CACHE_DIR,
  css: { postcss: { plugins: [tailwindcss()] } },
  plugins: [...(preview ? [previewPlugin()] : []), vinext()],
  server: { host: process.env.WORKBENCH_VITE_HOST || '127.0.0.1', port: 3010, strictPort: true,
    proxy: preview ? {} : { '/api': { target: process.env.RAG_API_PROXY_TARGET || 'http://127.0.0.1:8020', changeOrigin: true } } },
});
