import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
export default defineConfig({plugins:[react()],build:{rollupOptions:{output:{manualChunks:{react:['react','react-dom','react-router-dom','@tanstack/react-query'],charts:['recharts']}}}},server:{host:'127.0.0.1',proxy:{'/api':process.env.API_PROXY||'http://127.0.0.1:8000','/ws':{target:process.env.API_PROXY||'http://127.0.0.1:8000',ws:true}}}});
