import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../api/auth";
import {
  apiClient,
  clearCsrfToken,
  getCsrfToken,
  setCsrfToken,
  setUnauthorizedHandler,
  type DoctorResponse,
  type LoginResponse,
  type MeResponse,
  type MetricsOverviewResponse,
  type TelegramBindTokenResponse,
} from "../api/client";
import { AppRoutes } from "../App";
import { RU, formatRateLimitMessage } from "../i18n/ru";

const MOCK_DOCTOR: DoctorResponse = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Егорова Марина",
  email: "dr.egorova@clinic.example",
  telegram_bound: false,
  llm_enabled: false,
};

const MOCK_ME: MeResponse = {
  ...MOCK_DOCTOR,
  csrf_token: "csrf-me-token",
  global_llm_enabled: true,
};

const MOCK_LOGIN: LoginResponse = {
  doctor: MOCK_DOCTOR,
  csrf_token: "csrf-login-token",
};

const MOCK_OVERVIEW: MetricsOverviewResponse = {
  open_escalations: 3,
  open_consultations: 5,
  adherence_rate: 0.86,
  on_time_rate: 0.81,
  avg_first_response_min: 14.5,
  remote_resolution_rate: 0.72,
  delivery_within_60s_rate: 0.99,
  escalations_by_reason: {},
  daily_series: [],
};

const MOCK_BIND_TOKEN: TelegramBindTokenResponse = {
  bind_url: "https://t.me/adherence_demo_bot?start=docbind_synthetic123",
  expires_at: "2026-12-12T15:30:00Z",
};

const FORBIDDEN_UI_JARGON: ReadonlyArray<RegExp> = [
  /\bL3\b/i,
  /\bL4\b/i,
  /детерминирован/i,
  /шлюз деидентификации/i,
  /глобальный флаг/i,
  /триггер/i,
  /инициализац/i,
  /a-z,\s*0-9,\s*_/i,
  /HTTP 403/i,
  /red flag/i,
  /unreachable/i,
];

function expectNoForbiddenUiJargon(text: string | null | undefined): void {
  const normalized = text ?? "";
  for (const pattern of FORBIDDEN_UI_JARGON) {
    expect(normalized).not.toMatch(pattern);
  }
}

function jsonResponse(
  body: unknown,
  status = 200,
  headers?: Record<string, string>,
): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      ...headers,
    },
  });
}

function emptyResponse(status = 204): Response {
  return new Response(null, { status });
}

function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        retryDelay: 0,
        refetchOnWindowFocus: false,
      },
    },
  });
}

function renderApp(initialPath: string) {
  const queryClient = createTestQueryClient();
  const renderResult = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter
        initialEntries={[initialPath]}
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        <AuthProvider>
          <AppRoutes />
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...renderResult, queryClient };
}

function asRequest(input: Parameters<typeof globalThis.fetch>[0]): Request {
  if (input instanceof Request) {
    return input;
  }
  throw new Error("Expected Request object passed to fetch");
}

function getPathname(request: Request): string {
  return new URL(request.url, "http://localhost").pathname;
}

describe("API client and CSRF middleware", () => {
  it("injects X-CSRF-Token on mutating endpoints and omits it on GET /auth/me and POST /auth/login", async () => {
    const capturedRequests: Request[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      capturedRequests.push(request);
      const path = getPathname(request);

      if (path === "/api/v1/doctor/settings") {
        return jsonResponse({
          doctor: { ...MOCK_DOCTOR, llm_enabled: true },
        });
      }
      if (path === "/api/v1/doctor/telegram-bind-token") {
        return jsonResponse(MOCK_BIND_TOKEN, 201);
      }
      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/auth/login") {
        return jsonResponse(MOCK_LOGIN);
      }
      return jsonResponse({}, 404);
    });

    setCsrfToken("csrf-in-memory-token");

    await apiClient.PATCH("/api/v1/doctor/settings", {
      body: { llm_enabled: true },
    });
    await apiClient.POST("/api/v1/doctor/telegram-bind-token");
    await apiClient.GET("/api/v1/auth/me");
    await apiClient.POST("/api/v1/auth/login", {
      body: { email: MOCK_DOCTOR.email, password: "synthetic-password" },
    });

    expect(capturedRequests).toHaveLength(4);
    const [patchReq, bindReq, meReq, loginReq] = capturedRequests;

    expect(patchReq?.headers.get("X-CSRF-Token")).toBe("csrf-in-memory-token");
    expect(patchReq?.credentials).toBe("include");

    expect(bindReq?.headers.get("X-CSRF-Token")).toBe("csrf-in-memory-token");
    expect(bindReq?.credentials).toBe("include");

    expect(meReq?.headers.get("X-CSRF-Token")).toBeNull();
    expect(meReq?.credentials).toBe("include");

    expect(loginReq?.headers.get("X-CSRF-Token")).toBeNull();
    expect(loginReq?.credentials).toBe("include");
  });

  it("clears in-memory CSRF token and calls unauthorized handler on 401", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      jsonResponse(
        { error: { code: "UNAUTHORIZED", message: "Session expired" } },
        401,
      ),
    );

    const onUnauthorized = vi.fn();
    setCsrfToken("csrf-active-token");
    setUnauthorizedHandler(onUnauthorized);

    await apiClient.GET("/api/v1/metrics/overview", {
      params: { query: { days: 30 } },
    });

    expect(getCsrfToken()).toBeNull();
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it("does not clear CSRF token or call unauthorized handler on 401 from auth endpoints", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      jsonResponse(
        { error: { code: "UNAUTHORIZED", message: "Authentication required" } },
        401,
      ),
    );

    const onUnauthorized = vi.fn();
    setCsrfToken("csrf-active-token");
    setUnauthorizedHandler(onUnauthorized);

    await apiClient.POST("/api/v1/auth/login", {
      body: { email: MOCK_DOCTOR.email, password: "wrong-password" },
    });
    await apiClient.GET("/api/v1/auth/me");
    await apiClient.POST("/api/v1/auth/logout");

    expect(onUnauthorized).not.toHaveBeenCalled();
    expect(getCsrfToken()).toBe("csrf-active-token");
  });

  it("keeps CSRF token strictly in memory and clears it cleanly", () => {
    expect(getCsrfToken()).toBeNull();
    setCsrfToken("csrf-ephemeral-value");
    expect(getCsrfToken()).toBe("csrf-ephemeral-value");
    expect(document.cookie).not.toContain("csrf-ephemeral-value");

    clearCsrfToken();
    expect(getCsrfToken()).toBeNull();
  });
});

describe("LoginPage", () => {
  it("shows Russian validation error on empty submit without network requests", async () => {
    const fetchSpy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(jsonResponse({ error: { code: "UNAUTHORIZED", message: "" } }, 401));

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole(
      "heading",
      { name: RU.login.heading },
      { timeout: 3000 },
    );
    fetchSpy.mockClear();

    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    expect(screen.getByText(RU.login.errorEmailRequired)).toBeInTheDocument();
    expect(
      screen.getByText(RU.login.errorPasswordRequired),
    ).toBeInTheDocument();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("renders invalid-credentials error on 401 and keeps disclaimer visible", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse({ error: { code: "UNAUTHORIZED", message: "" } }, 401);
      }
      if (path === "/api/v1/auth/login") {
        return jsonResponse(
          {
            error: {
              code: "INVALID_CREDENTIALS",
              message: "Invalid credentials",
            },
          },
          401,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole("heading", { name: RU.login.heading });
    expect(screen.getByText(RU.app.disclaimer)).toBeInTheDocument();
    expectNoForbiddenUiJargon(document.body.textContent);

    await user.type(
      screen.getByLabelText(RU.login.emailLabel),
      "wrong@clinic.example",
    );
    await user.type(
      screen.getByLabelText(RU.login.passwordLabel),
      "wrong-password",
    );
    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    expect(
      await screen.findByText(RU.login.errorInvalidCredentials),
    ).toBeInTheDocument();
  });

  it("renders Russian rate-limit message with retry seconds on 429", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse({ error: { code: "UNAUTHORIZED", message: "" } }, 401);
      }
      if (path === "/api/v1/auth/login") {
        return jsonResponse(
          {
            error: {
              code: "RATE_LIMITED",
              message: "Too many login attempts",
              details: { retry_after_seconds: 45 },
            },
          },
          429,
          { "Retry-After": "45" },
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole("heading", { name: RU.login.heading });
    await user.type(
      screen.getByLabelText(RU.login.emailLabel),
      "limit@clinic.example",
    );
    await user.type(
      screen.getByLabelText(RU.login.passwordLabel),
      "synthetic-password",
    );
    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    const expectedMessage = formatRateLimitMessage(45);
    expect(await screen.findByText(expectedMessage)).toBeInTheDocument();
    expect(expectedMessage).toContain("45");
  });

  it("redirects to /patients and renders authenticated layout on 200 login", async () => {
    let authenticated = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        if (!authenticated) {
          return jsonResponse({ error: { code: "UNAUTHORIZED", message: "" } }, 401);
        }
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/auth/login") {
        authenticated = true;
        return jsonResponse(MOCK_LOGIN);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole("heading", { name: RU.login.heading });
    await user.type(
      screen.getByLabelText(RU.login.emailLabel),
      MOCK_DOCTOR.email,
    );
    await user.type(
      screen.getByLabelText(RU.login.passwordLabel),
      "synthetic-password",
    );
    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    expect(
      await screen.findByRole(
        "heading",
        { name: RU.routes.patients.title },
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(MOCK_DOCTOR.name)).toBeInTheDocument();
    expect(screen.getByText(RU.app.disclaimer)).toBeInTheDocument();
    expectNoForbiddenUiJargon(document.body.textContent);
  });

  it("ignores stale mount GET /auth/me 401 resolving after a successful login", async () => {
    let meCallCount = 0;
    let resolveInitialMe: ((response: Response) => void) | null = null;

    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        meCallCount += 1;
        if (meCallCount === 1) {
          return new Promise<Response>((resolve) => {
            resolveInitialMe = resolve;
          });
        }
        return Promise.resolve(jsonResponse(MOCK_ME));
      }
      if (path === "/api/v1/auth/login") {
        return Promise.resolve(jsonResponse(MOCK_LOGIN));
      }
      if (path === "/api/v1/metrics/overview") {
        return Promise.resolve(jsonResponse(MOCK_OVERVIEW));
      }
      return Promise.resolve(jsonResponse({}, 404));
    });

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole("heading", { name: RU.login.heading });
    await user.type(
      screen.getByLabelText(RU.login.emailLabel),
      MOCK_DOCTOR.email,
    );
    await user.type(
      screen.getByLabelText(RU.login.passwordLabel),
      "synthetic-password",
    );
    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    expect(
      await screen.findByRole("heading", { name: RU.routes.patients.title }),
    ).toBeInTheDocument();
    expect(getCsrfToken()).toBe(MOCK_ME.csrf_token);
    expect(resolveInitialMe).not.toBeNull();

    // Разрешаем задержавшийся начальный GET /auth/me с 401 уже после успешного входа.
    await act(async () => {
      resolveInitialMe?.(
        jsonResponse({ error: { code: "UNAUTHORIZED", message: "" } }, 401),
      );
      await Promise.resolve();
    });

    expect(
      screen.getByRole("heading", { name: RU.routes.patients.title }),
    ).toBeInTheDocument();
    expect(screen.getByText(MOCK_DOCTOR.name)).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: RU.login.heading }),
    ).not.toBeInTheDocument();
    expect(getCsrfToken()).toBe(MOCK_ME.csrf_token);
  });

  it("shows sessionCheckFailed on /login when GET /auth/me returns 500", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse(
          { error: { code: "INTERNAL_ERROR", message: "Backend unavailable" } },
          500,
        );
      }
      return jsonResponse({}, 404);
    });

    renderApp("/patients");

    expect(
      await screen.findByRole("heading", { name: RU.login.heading }),
    ).toBeInTheDocument();
    expect(screen.getByText(RU.login.sessionCheckFailed)).toBeInTheDocument();
  });

  it("shows sessionCheckFailed on /login when GET /auth/me fails with a network error", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(
      new TypeError("Failed to fetch"),
    );

    renderApp("/patients");

    expect(
      await screen.findByRole("heading", { name: RU.login.heading }),
    ).toBeInTheDocument();
    expect(screen.getByText(RU.login.sessionCheckFailed)).toBeInTheDocument();
  });

  it("renders Russian unavailable error on 500 from POST /auth/login", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse({ error: { code: "UNAUTHORIZED", message: "" } }, 401);
      }
      if (path === "/api/v1/auth/login") {
        return jsonResponse(
          { error: { code: "INTERNAL_ERROR", message: "Database timeout" } },
          500,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole("heading", { name: RU.login.heading });
    await user.type(
      screen.getByLabelText(RU.login.emailLabel),
      MOCK_DOCTOR.email,
    );
    await user.type(
      screen.getByLabelText(RU.login.passwordLabel),
      "synthetic-password",
    );
    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    expect(
      await screen.findByText(RU.login.errorUnavailable),
    ).toBeInTheDocument();
  });

  it("renders Russian validation error on 422 from POST /auth/login", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse({ error: { code: "UNAUTHORIZED", message: "" } }, 401);
      }
      if (path === "/api/v1/auth/login") {
        return jsonResponse(
          {
            error: {
              code: "VALIDATION_ERROR",
              message: "Invalid email format",
            },
          },
          422,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole("heading", { name: RU.login.heading });
    await user.type(
      screen.getByLabelText(RU.login.emailLabel),
      MOCK_DOCTOR.email,
    );
    await user.type(
      screen.getByLabelText(RU.login.passwordLabel),
      "synthetic-password",
    );
    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    expect(
      await screen.findByText(RU.login.errorValidation),
    ).toBeInTheDocument();
  });
});

describe("SettingsModal", () => {
  it("toggles auxiliary LLM setting via PATCH with CSRF header and updates aria-checked", async () => {
    const patchRequests: Request[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const path = getPathname(request);

      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (path === "/api/v1/doctor/settings" && request.method === "PATCH") {
        patchRequests.push(request);
        return jsonResponse({
          doctor: { ...MOCK_DOCTOR, llm_enabled: true },
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients");

    await screen.findByRole(
      "heading",
      { name: RU.routes.patients.title },
      { timeout: 3000 },
    );
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));

    const llmSwitch = await screen.findByRole("switch", {
      name: RU.settings.llmToggleLabel,
    });
    expect(llmSwitch).toHaveAttribute("aria-checked", "false");
    expectNoForbiddenUiJargon(document.body.textContent);

    await user.click(llmSwitch);

    await waitFor(() => {
      expect(llmSwitch).toHaveAttribute("aria-checked", "true");
    });
    expect(patchRequests).toHaveLength(1);
    expect(patchRequests[0]?.headers.get("X-CSRF-Token")).toBe(
      MOCK_ME.csrf_token,
    );
    expect(screen.getByText(RU.settings.llmSavedEnabled)).toBeInTheDocument();
  });

  it("keeps previous switch state and renders inline alert on PATCH error", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const path = getPathname(request);

      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (path === "/api/v1/doctor/settings" && request.method === "PATCH") {
        return jsonResponse(
          {
            error: {
              code: "CSRF_INVALID",
              message: "Invalid or missing CSRF token.",
            },
          },
          403,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients");

    await screen.findByRole(
      "heading",
      { name: RU.routes.patients.title },
      { timeout: 3000 },
    );
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));

    const llmSwitch = await screen.findByRole("switch", {
      name: RU.settings.llmToggleLabel,
    });
    await user.click(llmSwitch);

    expect(await screen.findByText(RU.errors.CSRF_INVALID)).toBeInTheDocument();
    expect(
      screen.queryByText("Invalid or missing CSRF token."),
    ).not.toBeInTheDocument();
    expect(llmSwitch).toHaveAttribute("aria-checked", "false");
  });

  it("disables LLM toggle and displays global-disabled alert when global_llm_enabled is false", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse({ ...MOCK_ME, global_llm_enabled: false });
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients");

    await screen.findByRole(
      "heading",
      { name: RU.routes.patients.title },
      { timeout: 3000 },
    );
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));

    const llmSwitch = await screen.findByRole("switch", {
      name: RU.settings.llmToggleLabel,
    });
    expect(llmSwitch).toBeDisabled();
    expect(
      screen.getByText(RU.settings.llmGloballyDisabled),
    ).toBeInTheDocument();
  });

  it("generates Telegram bind link, copies URL, and closes modal on Escape", async () => {
    const bindRequests: Request[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const path = getPathname(request);

      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (
        path === "/api/v1/doctor/telegram-bind-token" &&
        request.method === "POST"
      ) {
        bindRequests.push(request);
        return jsonResponse(MOCK_BIND_TOKEN, 201);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    const writeTextSpy = vi
      .spyOn(navigator.clipboard, "writeText")
      .mockResolvedValue(undefined);

    renderApp("/patients");

    await screen.findByRole(
      "heading",
      { name: RU.routes.patients.title },
      { timeout: 3000 },
    );
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));

    expect(screen.getByRole("dialog")).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.settings.generateLink }),
    );

    const bindInput = await screen.findByLabelText(RU.settings.bindUrlLabel);
    expect(bindInput).toHaveValue(MOCK_BIND_TOKEN.bind_url);
    expect(bindRequests).toHaveLength(1);
    expect(bindRequests[0]?.headers.get("X-CSRF-Token")).toBe(
      MOCK_ME.csrf_token,
    );
    expect(
      screen.getByText((content) =>
        content.includes(RU.settings.expiresPrefix),
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: RU.settings.regenerateBindLink }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: RU.settings.copy }));

    expect(writeTextSpy).toHaveBeenCalledWith(MOCK_BIND_TOKEN.bind_url);
    expect(
      await screen.findByRole("button", { name: RU.settings.copied }),
    ).toBeInTheDocument();

    await user.keyboard("{Escape}");
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
  });

  it("shows manual-copy warning when clipboard write is rejected", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const path = getPathname(request);

      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (
        path === "/api/v1/doctor/telegram-bind-token" &&
        request.method === "POST"
      ) {
        return jsonResponse(MOCK_BIND_TOKEN, 201);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(
      new Error("Permission denied"),
    );

    renderApp("/patients");

    await screen.findByRole(
      "heading",
      { name: RU.routes.patients.title },
      { timeout: 3000 },
    );
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));
    await user.click(
      screen.getByRole("button", { name: RU.settings.generateLink }),
    );
    await screen.findByLabelText(RU.settings.bindUrlLabel);

    await user.click(screen.getByRole("button", { name: RU.settings.copy }));
    expect(await screen.findByText(RU.settings.copyError)).toBeInTheDocument();
  });

  it("keeps SettingsModal open and shows Russian alert on telegram-bind-token 500", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const path = getPathname(request);

      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (
        path === "/api/v1/doctor/telegram-bind-token" &&
        request.method === "POST"
      ) {
        return jsonResponse(
          {
            error: {
              code: "INTERNAL_ERROR",
              message: "Unexpected server failure",
            },
          },
          500,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients");

    await screen.findByRole(
      "heading",
      { name: RU.routes.patients.title },
      { timeout: 3000 },
    );
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));

    await user.click(
      screen.getByRole("button", { name: RU.settings.generateLink }),
    );

    expect(await screen.findByText(RU.common.requestError)).toBeInTheDocument();
    expect(
      screen.queryByText("Unexpected server failure"),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });
});

describe("Layout", () => {
  it("renders disclaimer, live badges from metrics overview, and logs out with CSRF header", async () => {
    const logoutRequests: Request[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const path = getPathname(request);

      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (path === "/api/v1/auth/logout" && request.method === "POST") {
        logoutRequests.push(request);
        return emptyResponse(204);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients");

    await screen.findByRole("heading", { name: RU.routes.patients.title });
    expect(screen.getByText(RU.app.disclaimer)).toBeInTheDocument();

    const nav = screen.getByRole("navigation", { name: RU.nav.ariaLabel });
    const consultationsLink = within(nav).getByRole("link", {
      name: /Консультации/,
    });
    const escalationsLink = within(nav).getByRole("link", {
      name: /Эскалации/,
    });

    expect(await within(consultationsLink).findByText("5")).toBeInTheDocument();
    expect(await within(escalationsLink).findByText("3")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: RU.nav.logout }));

    expect(
      await screen.findByRole("heading", { name: RU.login.heading }),
    ).toBeInTheDocument();
    expect(logoutRequests).toHaveLength(1);
    expect(logoutRequests[0]?.headers.get("X-CSRF-Token")).toBe(
      MOCK_ME.csrf_token,
    );
    expect(getCsrfToken()).toBeNull();
  });

  it("keeps navigation usable and hides count badges when overview request fails", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        return jsonResponse(
          { error: { code: "INTERNAL_ERROR", message: "Server error" } },
          500,
        );
      }
      return jsonResponse({}, 404);
    });

    renderApp("/patients");

    await screen.findByRole("heading", { name: RU.routes.patients.title });
    const nav = screen.getByRole("navigation", { name: RU.nav.ariaLabel });

    expect(
      within(nav).getByRole("link", { name: RU.nav.patients }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("link", { name: RU.nav.consultations }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("link", { name: RU.nav.escalations }),
    ).toBeInTheDocument();
    expect(
      within(nav).getByRole("link", { name: RU.nav.dashboard }),
    ).toBeInTheDocument();
  });

  it("hides stale count badges when overview refetch fails after an initial 200", async () => {
    let failOverview = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        if (failOverview) {
          return jsonResponse(
            { error: { code: "INTERNAL_ERROR", message: "Server error" } },
            500,
          );
        }
        return jsonResponse(MOCK_OVERVIEW);
      }
      return jsonResponse({}, 404);
    });

    const { queryClient } = renderApp("/patients");

    await screen.findByRole("heading", { name: RU.routes.patients.title });
    const nav = screen.getByRole("navigation", { name: RU.nav.ariaLabel });
    const consultationsLink = within(nav).getByRole("link", {
      name: /Консультации/,
    });
    const escalationsLink = within(nav).getByRole("link", {
      name: /Эскалации/,
    });

    expect(await within(consultationsLink).findByText("5")).toBeInTheDocument();
    expect(await within(escalationsLink).findByText("3")).toBeInTheDocument();

    failOverview = true;
    await act(async () => {
      await queryClient.refetchQueries({
        queryKey: ["metrics", "overview", 30],
      });
    });

    await waitFor(() => {
      expect(within(consultationsLink).queryByText("5")).not.toBeInTheDocument();
      expect(within(escalationsLink).queryByText("3")).not.toBeInTheDocument();
    });
  });

  it("clears cache, clears CSRF token, and redirects to /login when /metrics/overview returns 401", async () => {
    let expireSession = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (path === "/api/v1/metrics/overview") {
        if (expireSession) {
          return jsonResponse(
            { error: { code: "UNAUTHORIZED", message: "Session expired" } },
            401,
          );
        }
        return jsonResponse(MOCK_OVERVIEW);
      }
      return jsonResponse({}, 404);
    });

    const { queryClient } = renderApp("/patients");

    await screen.findByRole("heading", { name: RU.routes.patients.title });
    const nav = screen.getByRole("navigation", { name: RU.nav.ariaLabel });
    expect(await within(nav).findByText("5")).toBeInTheDocument();
    expect(getCsrfToken()).toBe(MOCK_ME.csrf_token);
    expect(queryClient.getQueryCache().getAll().length).toBeGreaterThan(0);

    expireSession = true;
    await act(async () => {
      await queryClient.refetchQueries({
        queryKey: ["metrics", "overview", 30],
      });
    });

    expect(
      await screen.findByRole("heading", { name: RU.login.heading }),
    ).toBeInTheDocument();
    expect(getCsrfToken()).toBeNull();
    expect(queryClient.getQueryCache().getAll()).toHaveLength(0);
  });

  it("ignores stale 401 from a previous session after a new CSRF token is issued", async () => {
    const staleDeferred: { resolve: ((response: Response) => void) | null } = {
      resolve: null,
    };
    const onUnauthorized = vi.fn();

    setCsrfToken("csrf-old-session");
    setUnauthorizedHandler(onUnauthorized);

    vi.spyOn(globalThis, "fetch").mockImplementation(() => {
      return new Promise<Response>((resolve) => {
        staleDeferred.resolve = resolve;
      });
    });

    const stalePromise = apiClient.GET("/api/v1/metrics/overview", {
      params: { query: { days: 30 } },
    });

    await waitFor(() => {
      expect(staleDeferred.resolve).not.toBeNull();
    });

    // Имитируем вход нового врача до прихода запоздалого 401 от старой сессии.
    setCsrfToken("csrf-new-session");
    staleDeferred.resolve?.(
      jsonResponse(
        { error: { code: "UNAUTHORIZED", message: "Expired" } },
        401,
      ),
    );
    await stalePromise;

    expect(onUnauthorized).not.toHaveBeenCalled();
    expect(getCsrfToken()).toBe("csrf-new-session");
  });

  it("does not stick in loading state when a failed login races with initial GET /auth/me", async () => {
    const initialMeDeferred: {
      resolve: ((response: Response) => void) | null;
    } = { resolve: null };

    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const path = getPathname(asRequest(input));
      if (path === "/api/v1/auth/me") {
        return new Promise<Response>((resolve) => {
          initialMeDeferred.resolve = resolve;
        });
      }
      if (path === "/api/v1/auth/login") {
        return Promise.resolve(
          jsonResponse(
            { error: { code: "UNAUTHORIZED", message: "Bad credentials" } },
            401,
          ),
        );
      }
      return Promise.resolve(jsonResponse({}, 404));
    });

    const user = userEvent.setup();
    renderApp("/login");

    await screen.findByRole("heading", { name: RU.login.heading });
    await user.type(
      screen.getByLabelText(RU.login.emailLabel),
      MOCK_DOCTOR.email,
    );
    await user.type(
      screen.getByLabelText(RU.login.passwordLabel),
      "wrong-password",
    );
    await user.click(screen.getByRole("button", { name: RU.login.submit }));

    expect(
      await screen.findByText(RU.login.errorInvalidCredentials),
    ).toBeInTheDocument();

    initialMeDeferred.resolve?.(
      jsonResponse({ error: { code: "UNAUTHORIZED", message: "No session" } }, 401),
    );

    // Повторная проверка состояния: страница входа остаётся активной и не зависает на спиннере.
    expect(
      screen.getByRole("heading", { name: RU.login.heading }),
    ).toBeInTheDocument();
  });

  it("does not display stale SettingsModal banner if closed before PATCH settles", async () => {
    const patchDeferred: { resolve: ((response: Response) => void) | null } = {
      resolve: null,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const request = asRequest(input);
      const path = getPathname(request);

      if (path === "/api/v1/auth/me") {
        return Promise.resolve(jsonResponse(MOCK_ME));
      }
      if (path === "/api/v1/metrics/overview") {
        return Promise.resolve(jsonResponse(MOCK_OVERVIEW));
      }
      if (path === "/api/v1/doctor/settings" && request.method === "PATCH") {
        return new Promise<Response>((resolve) => {
          patchDeferred.resolve = resolve;
        });
      }
      return Promise.resolve(jsonResponse({}, 404));
    });

    const user = userEvent.setup();
    renderApp("/patients");

    await screen.findByRole(
      "heading",
      { name: RU.routes.patients.title },
      { timeout: 3000 },
    );
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));
    await user.click(
      screen.getByRole("switch", { name: RU.settings.llmToggleLabel }),
    );
    await waitFor(() => {
      expect(patchDeferred.resolve).not.toBeNull();
    });

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await act(async () => {
      patchDeferred.resolve?.(
        jsonResponse({
          doctor: { ...MOCK_DOCTOR, llm_enabled: true },
        }),
      );
      await Promise.resolve();
    });

    // При повторном открытии устаревшее уведомление об успешном сохранении не появляется.
    await user.click(screen.getByRole("button", { name: RU.nav.settings }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(
      screen.queryByText(RU.settings.llmSavedEnabled),
    ).not.toBeInTheDocument();
  });

  it("restores body scroll cleanly with ref-counted overlay locks", async () => {
    const { lockBodyScroll } = await import("../components/ui/overlay");
    document.body.style.overflow = "";

    const unlockFirst = lockBodyScroll();
    expect(document.body.style.overflow).toBe("hidden");

    const unlockSecond = lockBodyScroll();
    expect(document.body.style.overflow).toBe("hidden");

    // Снимаем блокировки не в порядке LIFO: прокрутка остаётся заблокированной до последнего unlock.
    unlockFirst();
    expect(document.body.style.overflow).toBe("hidden");

    unlockSecond();
    expect(document.body.style.overflow).toBe("");
  });

  it("wraps Shift+Tab from focused overlay container to last focusable element", async () => {
    const { registerFocusTrap } = await import("../components/ui/overlay");
    const container = document.createElement("div");
    container.tabIndex = -1;
    const firstBtn = document.createElement("button");
    firstBtn.textContent = "Первый";
    const lastBtn = document.createElement("button");
    lastBtn.textContent = "Последний";
    container.append(firstBtn, lastBtn);
    document.body.appendChild(container);

    const unregister = registerFocusTrap(() => container);
    try {
      container.focus();
      expect(document.activeElement).toBe(container);

      const shiftTabFromContainer = new KeyboardEvent("keydown", {
        key: "Tab",
        shiftKey: true,
        cancelable: true,
      });
      window.dispatchEvent(shiftTabFromContainer);
      expect(shiftTabFromContainer.defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(lastBtn);

      const tabFromLast = new KeyboardEvent("keydown", {
        key: "Tab",
        shiftKey: false,
        cancelable: true,
      });
      window.dispatchEvent(tabFromLast);
      expect(tabFromLast.defaultPrevented).toBe(true);
      expect(document.activeElement).toBe(firstBtn);
    } finally {
      unregister();
      container.remove();
    }
  });
});
