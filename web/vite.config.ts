import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The built interface is served by the local Python service from studio/static.
export default defineConfig({
  plugins: [react()],
  base: "./",
  build: { outDir: "../studio/static", emptyOutDir: true, chunkSizeWarningLimit: 1200 },
  server: { port: 5173, proxy: { "/api": "http://127.0.0.1:8765", "/ws": { target: "ws://127.0.0.1:8765", ws: true } } },
});
