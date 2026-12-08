import path from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const VENDOR_REACT_PACKAGES = new Set([
  "react",
  "react-dom",
  "scheduler",
  "react-router",
  "react-router-dom",
  "@remix-run/router",
  "@tanstack/react-query",
  "@tanstack/query-core",
]);

const CHARTS_PACKAGES = new Set([
  "recharts",
  "victory-vendor",
  "react-smooth",
  "recharts-scale",
  "decimal.js-light",
  "lodash",
  "eventemitter3",
]);

function getNodeModulePackage(id: string): string | null {
  const normalized = id.replace(/\\/g, "/");
  const marker = "/node_modules/";
  const idx = normalized.lastIndexOf(marker);
  if (idx === -1) {
    return null;
  }
  const rest = normalized.slice(idx + marker.length);
  const parts = rest.split("/");
  if (parts[0]?.startsWith("@") && parts[1]) {
    return `${parts[0]}/${parts[1]}`;
  }
  return parts[0] ?? null;
}

export default defineConfig({
  cacheDir: path.resolve(__dirname, "node_modules/.vite"),
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: false,
      },
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id: string) {
          const pkg = getNodeModulePackage(id);
          if (!pkg) {
            return undefined;
          }
          if (CHARTS_PACKAGES.has(pkg) || pkg.startsWith("d3-")) {
            return "charts";
          }
          if (VENDOR_REACT_PACKAGES.has(pkg)) {
            return "vendor-react";
          }
          if (pkg === "lucide-react") {
            return "icons";
          }
          return undefined;
        },
      },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/__tests__/setup.ts"],
    exclude: ["**/node_modules/**", "**/dist/**"],
    css: false,
    clearMocks: true,
  },
});
