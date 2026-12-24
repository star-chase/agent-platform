import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "node:path";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      "/workflows": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/tasks": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/approvals": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/health": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/agent": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/domains": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/playbooks": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/artifacts": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/brands": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/memories": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/compliance": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/materials": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/auth": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/arena": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      "/evolutions": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: path.resolve(__dirname, "../web"),
    emptyOutDir: true,
    sourcemap: false,
  },
});
