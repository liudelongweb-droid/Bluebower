import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    // 本地开发模拟 §9.2 的 ingress 路径路由 —— 于是开发与生产都是同源，
    // 不需要在任何环境配 CORS。
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
        // SSE 必须关缓冲
        configure: (proxy) => {
          proxy.on("proxyRes", (proxyRes) => {
            proxyRes.headers["cache-control"] = "no-cache";
          });
        },
      },
    },
  },
  build: {
    // nginx 托管静态产物，镜像 ~20MB（§9.1 不用 Next.js 的理由之一）
    outDir: "dist",
    sourcemap: true,
  },
});
