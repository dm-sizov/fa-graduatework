import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

import "@testing-library/jest-dom/vitest";

// Node.js Undici Request отклоняет относительные пути, в отличие от браузерного Fetch API.
// Патчим до первого импорта api/client, так как openapi-fetch фиксирует globalThis.Request при createClient().
const NativeRequest = globalThis.Request;

function normalizeRequestInit(init?: RequestInit): RequestInit | undefined {
  if (!init?.signal) {
    return init;
  }
  try {
    // В Vitest + jsdom TanStack Query передаёт AbortSignal из jsdom, который отклоняет нативный Undici Request.
    new NativeRequest("http://localhost", { signal: init.signal });
    return init;
  } catch {
    const rest: RequestInit = { ...init };
    delete rest.signal;
    return rest;
  }
}

class JsdomRelativeRequest extends NativeRequest {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    const baseOrigin =
      window.location.origin && window.location.origin !== "null"
        ? window.location.origin
        : "http://localhost";
    const resolvedInput =
      typeof input === "string" && input.startsWith("/")
        ? new URL(input, baseOrigin).toString()
        : input;

    super(resolvedInput, normalizeRequestInit(init));
  }
}

globalThis.Request = JsdomRelativeRequest;

// Recharts ResponsiveContainer использует ResizeObserver, отсутствующий в jsdom.
if (typeof globalThis.ResizeObserver === "undefined") {
  class JsdomResizeObserver implements ResizeObserver {
    observe(): void {}
    unobserve(): void {}
    disconnect(): void {}
  }
  globalThis.ResizeObserver = JsdomResizeObserver;
}

afterEach(async () => {
  cleanup();
  const { clearCsrfToken, setUnauthorizedHandler } = await import(
    "../api/client"
  );
  clearCsrfToken();
  setUnauthorizedHandler(null);
  vi.restoreAllMocks();
});
