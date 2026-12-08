import createClient, { type Middleware } from "openapi-fetch";

import type { components, paths } from "./schema";

export type DoctorResponse = components["schemas"]["DoctorResponse"];
export type MeResponse = components["schemas"]["MeResponse"];
export type LoginResponse = components["schemas"]["LoginResponse"];
export type DoctorSettingsResponse =
  components["schemas"]["DoctorSettingsResponse"];
export type TelegramBindTokenResponse =
  components["schemas"]["TelegramBindTokenResponse"];
export type MetricsOverviewResponse =
  components["schemas"]["MetricsOverviewResponse"];

export interface ApiError {
  status: number;
  code: string;
  message: string;
  retryAfterSeconds: number | null;
}

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

// Токен хранится только в памяти процесса, чтобы исключить доступ через веб-хранилище.
let csrfToken: string | null = null;
let unauthorizedHandler: (() => void) | null = null;
// Номер поколения сессии не даёт запоздалому 401 от прошлой сессии сбросить нового врача.
let sessionGeneration = 0;
const requestGenerations = new WeakMap<Request, number>();

export function getCsrfToken(): string | null {
  return csrfToken;
}

export function setCsrfToken(token: string): void {
  if (csrfToken !== token) {
    sessionGeneration += 1;
  }
  csrfToken = token;
}

export function clearCsrfToken(): void {
  sessionGeneration += 1;
  csrfToken = null;
}

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

export function isApiError(value: unknown): value is ApiError {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value["status"] === "number" &&
    typeof value["code"] === "string" &&
    typeof value["message"] === "string" &&
    (value["retryAfterSeconds"] === null ||
      typeof value["retryAfterSeconds"] === "number")
  );
}

function parseRetryAfterHeader(response?: Response): number | null {
  const headerValue = response?.headers.get("Retry-After");
  if (!headerValue) {
    return null;
  }
  const parsed = Number.parseInt(headerValue, 10);
  if (Number.isFinite(parsed) && parsed > 0) {
    return parsed;
  }
  return null;
}

export function extractApiError(error: unknown, response?: Response): ApiError {
  const status = response?.status ?? 0;
  let code = "UNKNOWN_ERROR";
  let message = "";
  let retryAfterSeconds: number | null = null;

  if (isRecord(error) && isRecord(error["error"])) {
    const inner = error["error"];
    if (typeof inner["code"] === "string" && inner["code"].length > 0) {
      code = inner["code"];
    }
    if (typeof inner["message"] === "string") {
      message = inner["message"];
    }
    if (isRecord(inner["details"])) {
      const retryRaw = inner["details"]["retry_after_seconds"];
      if (
        typeof retryRaw === "number" &&
        Number.isFinite(retryRaw) &&
        retryRaw > 0
      ) {
        retryAfterSeconds = retryRaw;
      }
    }
  }

  if (retryAfterSeconds === null) {
    retryAfterSeconds = parseRetryAfterHeader(response);
  }

  return {
    status,
    code,
    message,
    retryAfterSeconds,
  };
}

function resolvePath(request: Request, schemaPath?: string): string {
  if (schemaPath && schemaPath.length > 0) {
    return schemaPath;
  }
  return new URL(request.url, "http://localhost").pathname;
}

const csrfAndAuthMiddleware: Middleware = {
  onRequest({ request, schemaPath }) {
    const method = request.method.toUpperCase();
    const path = resolvePath(request, schemaPath);
    requestGenerations.set(request, sessionGeneration);

    if (
      MUTATING_METHODS.has(method) &&
      path !== "/api/v1/auth/login" &&
      csrfToken !== null &&
      csrfToken !== ""
    ) {
      request.headers.set("X-CSRF-Token", csrfToken);
    }

    return request;
  },
  onResponse({ request, response, schemaPath }) {
    const path = resolvePath(request, schemaPath);
    const requestGen = requestGenerations.get(request);
    const isCurrentSession =
      requestGen === undefined || requestGen === sessionGeneration;

    if (
      response.status === 401 &&
      isCurrentSession &&
      path !== "/api/v1/auth/login" &&
      path !== "/api/v1/auth/me" &&
      path !== "/api/v1/auth/logout"
    ) {
      clearCsrfToken();
      unauthorizedHandler?.();
    }

    return response;
  },
};

export const apiClient = createClient<paths>({
  baseUrl: "",
  credentials: "include",
  // Проксируем через globalThis.fetch, чтобы тесты могли перехватывать вызовы без пересоздания клиента.
  fetch: (request) => globalThis.fetch(request),
});

apiClient.use(csrfAndAuthMiddleware);
