import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Tauri expects a fixed port in development and a static build in dist/.
export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: { port: 1420, strictPort: true },
  build: { target: "es2022", sourcemap: false },
});
