import { MemoryRouter, useNavigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AuthProvider } from "../api/auth";
import type { MeResponse, MetricsOverviewResponse } from "../api/client";
import { AppRoutes } from "../App";
import type {
  ConsultationDetailResponse,
  ConsultationSummary,
  EscalationDetail,
  LlmArtifactResponse,
} from "../hooks/useClinicalWork";
import { RU } from "../i18n/ru";
import {
  getEscalationContextEntries,
  stripLlmDisclaimerPrefix,
} from "../lib/clinical";

const CSRF_TOKEN = "csrf-work-test-token";

const MOCK_ME: MeResponse = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Егорова Марина",
  email: "dr.egorova@clinic.example",
  telegram_bound: true,
  llm_enabled: true,
  global_llm_enabled: true,
  csrf_token: CSRF_TOKEN,
};

const MOCK_OVERVIEW_30: MetricsOverviewResponse = {
  open_escalations: 3,
  open_consultations: 2,
  adherence_rate: 0.88,
  on_time_rate: 0.82,
  avg_first_response_min: 14.5,
  remote_resolution_rate: 0.74,
  delivery_within_60s_rate: 0.99,
  escalations_by_reason: {
    red_flag: 2,
    miss_streak: 4,
    sla: 1,
  },
  daily_series: [
    {
      date: "2026-12-09",
      taken: 18,
      skipped: 1,
      missed: 1,
      adherence_rate: 0.9,
    },
    {
      date: "2026-12-10",
      taken: 17,
      skipped: 1,
      missed: 2,
      adherence_rate: 0.85,
    },
  ],
};

const MOCK_OVERVIEW_7: MetricsOverviewResponse = {
  open_escalations: 1,
  open_consultations: 1,
  adherence_rate: 0.91,
  on_time_rate: 0.87,
  avg_first_response_min: 9.2,
  remote_resolution_rate: 0.8,
  delivery_within_60s_rate: 1.0,
  escalations_by_reason: {},
  daily_series: [],
};

const XSS_PAYLOAD = "<script>alert(1)</script><img src=x onerror=alert(1)>";

const MOCK_CONSULTATION_OPEN: ConsultationSummary = {
  id: "cons-1",
  patient_id: "pat-1",
  patient_display_name: "Козлов Артём (ID-01)",
  source: "triage",
  status: "queued",
  created_at: "2026-12-10T10:00:00Z",
  sla_deadline_at: "2026-12-10T14:00:00Z",
};

const MOCK_CONSULTATION_DETAIL: ConsultationDetailResponse = {
  consultation: MOCK_CONSULTATION_OPEN,
  latest_draft: null,
  messages: [
    {
      id: "msg-1",
      consultation_id: "cons-1",
      author: "patient",
      body: XSS_PAYLOAD,
      created_at: "2026-12-10T10:01:00Z",
      attachments: [
        {
          id: "att-1",
          mime_type: "image/jpeg",
          size_bytes: 245760,
          created_at: "2026-12-10T10:01:00Z",
        },
      ],
    },
  ],
};

const MOCK_ESCALATION_OPEN: EscalationDetail = {
  id: "esc-1",
  patient_id: "pat-1",
  patient_display_name: "Козлов Артём (ID-01)",
  level: "urgent",
  reason: "red_flag",
  status: "open",
  linked_consultation_id: null,
  context: {
    rule_id: "RF_FEVER_HIGH",
    trigger: "metric",
    triage_session_id: "ts-secret-open",
  },
  created_at: "2026-12-10T11:00:00Z",
};

const MOCK_ESCALATION_ACK: EscalationDetail = {
  ...MOCK_ESCALATION_OPEN,
  id: "esc-2",
  status: "ack",
  linked_consultation_id: "cons-linked-1",
  context: {
    rule_id: "RF_PAIN_SPIKE",
    trigger: "checkin",
  },
  acked_at: "2026-12-10T11:15:00Z",
};

const MOCK_ESCALATION_CLOSED: EscalationDetail = {
  ...MOCK_ESCALATION_ACK,
  id: "esc-3",
  status: "closed",
  linked_consultation_id: null,
  context: {
    rule_id: "RF_MISS_STREAK",
    missed_count: 3,
    streak_start_occurrence_id: "occ-secret-closed",
  },
  closed_at: "2026-12-10T12:00:00Z",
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

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function asRequest(input: Parameters<typeof globalThis.fetch>[0]): Request {
  if (input instanceof Request) {
    return input;
  }
  throw new Error("Expected Request object");
}

function getUrl(request: Request): URL {
  return new URL(request.url, "http://localhost");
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

function TestConsultationNavButton({
  to,
  label,
}: {
  to: string;
  label: string;
}) {
  const navigate = useNavigate();
  return (
    <button type="button" onClick={() => navigate(to)}>
      {label}
    </button>
  );
}

function renderApp(initialPath: string, extraNode?: React.ReactNode) {
  const queryClient = createTestQueryClient();
  const result = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter
        initialEntries={[initialPath]}
        future={{ v7_startTransition: true, v7_relativeSplatPath: true }}
      >
        <AuthProvider>
          <AppRoutes />
          {extraNode}
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, queryClient };
}

describe("ConsultationsPage XSS safety, photo attachments, L3 draft, reply and close", () => {
  it("renders malicious patient payload strictly as plain text and opens/closes same-origin attachment lightbox", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = getUrl(asRequest(input));
      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/consultations") {
        return jsonResponse({
          items: [MOCK_CONSULTATION_OPEN],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-1") {
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/consultations");

    // XSS-строка выводится как обычный текст, без создания <script> и <img src="x">.
    expect(
      await screen.findByText(XSS_PAYLOAD, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(document.querySelectorAll("script")).toHaveLength(0);
    expect(document.querySelectorAll('img[src="x"]')).toHaveLength(0);
    expectNoForbiddenUiJargon(document.body.textContent);

    const attachmentImg = screen.getByRole("img", {
      name: `${RU.consultations.attachmentAltPrefix} 1`,
    });
    expect(attachmentImg).toHaveAttribute(
      "src",
      "/api/v1/consultations/cons-1/attachments/att-1",
    );

    await user.click(attachmentImg);
    const lightbox = await screen.findByRole("dialog");
    expect(
      within(lightbox).getByRole("img", {
        name: `${RU.consultations.attachmentAltPrefix} 1`,
      }),
    ).toHaveAttribute(
      "src",
      "/api/v1/consultations/cons-1/attachments/att-1",
    );

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.error(attachmentImg);
    expect(
      await screen.findByText(RU.consultations.attachmentError),
    ).toBeInTheDocument();
  });

  it("polls L3 draft without auto-sending, shows review banner, sends reply and closes consultation with CSRF", async () => {
    let consultationStatus: ConsultationSummary["status"] = "queued";
    let consultationOutcome: ConsultationSummary["outcome"] = null;
    const messages = [...MOCK_CONSULTATION_DETAIL.messages];

    const draftRequests: Request[] = [];
    const replyRequests: Array<{ request: Request; body: unknown }> = [];
    const closeRequests: Array<{ request: Request; body: unknown }> = [];
    let draftPollCount = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/consultations" && request.method === "GET") {
        return jsonResponse({
          items: [
            {
              ...MOCK_CONSULTATION_OPEN,
              status: consultationStatus,
              outcome: consultationOutcome,
            },
          ],
          next_cursor: null,
        });
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1" &&
        request.method === "GET"
      ) {
        return jsonResponse({
          consultation: {
            ...MOCK_CONSULTATION_OPEN,
            status: consultationStatus,
            outcome: consultationOutcome,
          },
          latest_draft: null,
          messages,
        });
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1/llm-draft" &&
        request.method === "POST"
      ) {
        draftRequests.push(request);
        return jsonResponse({ artifact_id: "art-l3-1", status: "pending" }, 202);
      }
      if (url.pathname === "/api/v1/llm-artifacts/art-l3-1") {
        draftPollCount += 1;
        const base: Omit<LlmArtifactResponse, "status" | "content"> = {
          id: "art-l3-1",
          role: "L3_draft",
          provider: "fake",
          prompt_version: "l3_draft_v1",
          created_at: "2026-12-10T10:05:00Z",
          validator_passed: true,
        };
        if (draftPollCount === 1) {
          return jsonResponse({ ...base, status: "pending", content: null });
        }
        return jsonResponse({
          ...base,
          status: "ready",
          content:
            "Подготовлено ИИ (черновик).\n\nЗдравствуйте! Продолжайте наблюдение и измерьте температуру повторно.",
        });
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1/messages" &&
        request.method === "POST"
      ) {
        const body: unknown = await request.clone().json();
        replyRequests.push({ request, body });
        consultationStatus = "answered";
        const replyText =
          typeof body === "object" &&
          body !== null &&
          "body" in body &&
          typeof body.body === "string"
            ? body.body
            : "";
        const createdMessage = {
          id: "msg-2",
          consultation_id: "cons-1",
          author: "doctor" as const,
          body: replyText,
          created_at: "2026-12-10T10:06:00Z",
          attachments: [],
        };
        messages.push(createdMessage);
        return jsonResponse({ message: createdMessage }, 201);
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1/close" &&
        request.method === "POST"
      ) {
        const body: unknown = await request.clone().json();
        closeRequests.push({ request, body });
        consultationStatus = "closed";
        consultationOutcome = "remote_resolved";
        return jsonResponse({
          consultation: {
            ...MOCK_CONSULTATION_OPEN,
            status: "closed",
            outcome: "remote_resolved",
            closed_at: "2026-12-10T10:10:00Z",
          },
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/consultations");

    expect(await screen.findByText(XSS_PAYLOAD)).toBeInTheDocument();

    // Запуск генерации черновика -> поллинг pending -> ready -> вставка в textarea без автоотправки.
    const draftBtn = screen.getByRole("button", {
      name: RU.consultations.draftButton,
    });
    expect(draftBtn.querySelector(".lucide-pen-line")).not.toBeNull();
    expect(
      document.querySelector(`.lucide-${"spar"}${"kles"}`),
    ).toBeNull();
    expect(RU.consultations.draftButton).toBe("Подготовить черновик");
    await user.click(draftBtn);
    expect(
      await screen.findByText(RU.llm.draftReviewBanner, {}, { timeout: 5000 }),
    ).toBeInTheDocument();

    const textarea = screen.getByLabelText(RU.consultations.replyLabel);
    expect(textarea).toHaveValue(
      "Здравствуйте! Продолжайте наблюдение и измерьте температуру повторно.",
    );
    expect(draftRequests[0]?.headers.get("X-CSRF-Token")).toBe(CSRF_TOKEN);
    expect(replyRequests).toHaveLength(0);

    await user.click(
      screen.getByRole("button", { name: RU.consultations.sendButton }),
    );
    await waitFor(() => {
      expect(replyRequests).toHaveLength(1);
    });
    expect(replyRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(replyRequests[0]?.body).toEqual({
      body: "Здравствуйте! Продолжайте наблюдение и измерьте температуру повторно.",
    });
    expect(JSON.stringify(replyRequests[0]?.body)).not.toContain(
      "Подготовлено ИИ",
    );
    expect(textarea).toHaveValue("");

    await user.click(
      screen.getByRole("button", { name: RU.consultations.closeButton }),
    );
    const dialog = await screen.findByRole("dialog");
    await user.type(
      within(dialog).getByLabelText(RU.consultations.closingNoteLabel),
      "Пациент проинструктирован дистанционно",
    );
    await user.click(
      within(dialog).getByRole("button", {
        name: RU.consultations.confirmCloseButton,
      }),
    );

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(closeRequests).toHaveLength(1);
    expect(closeRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(closeRequests[0]?.body).toEqual({
      outcome: "remote_resolved",
      closing_note: "Пациент проинструктирован дистанционно",
    });
    expect(
      await screen.findByText(RU.consultationOutcome.remote_resolved),
    ).toBeInTheDocument();
    expect(screen.getByText(RU.consultations.closedNotice)).toBeInTheDocument();
  });

  it("never overwrites doctor typed text when L3 draft finishes polling and offers explicit insert button", async () => {
    const artifactDeferred: { resolve: ((res: Response) => void) | null } = {
      resolve: null,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/consultations" && request.method === "GET") {
        return jsonResponse({
          items: [MOCK_CONSULTATION_OPEN],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-1") {
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1/llm-draft" &&
        request.method === "POST"
      ) {
        return jsonResponse(
          { artifact_id: "art-l3-nonoverwrite", status: "pending" },
          202,
        );
      }
      if (url.pathname === "/api/v1/llm-artifacts/art-l3-nonoverwrite") {
        return new Promise<Response>((resolve) => {
          artifactDeferred.resolve = resolve;
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/consultations");

    expect(await screen.findByText(XSS_PAYLOAD)).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.consultations.draftButton }),
    );
    await waitFor(() => {
      expect(artifactDeferred.resolve).not.toBeNull();
    });

    const textarea = screen.getByLabelText(RU.consultations.replyLabel);
    await user.type(textarea, "Мой собственный ответ пациенту");

    await act(async () => {
      artifactDeferred.resolve?.(
        jsonResponse({
          id: "art-l3-nonoverwrite",
          role: "L3_draft",
          provider: "fake",
          prompt_version: "l3_draft_v1",
          created_at: "2026-12-10T10:05:00Z",
          validator_passed: true,
          status: "ready",
          content: "Черновик ИИ для ручной вставки.",
        }),
      );
      await Promise.resolve();
    });

    const insertBtn = await screen.findByRole("button", {
      name: RU.consultations.insertDraftButton,
    });
    expect(screen.getByText(RU.llm.draftReviewBanner)).toBeInTheDocument();
    expect(
      screen.getByText("Черновик ИИ для ручной вставки."),
    ).toBeInTheDocument();
    expect(textarea).toHaveValue("Мой собственный ответ пациенту");

    await user.click(insertBtn);
    expect(textarea).toHaveValue("Черновик ИИ для ручной вставки.");
  });

  it("handles reply 409 keeping text, close 409 keeping modal open with refetch, visit_required with null closing_note, server status=open pagination, and poll=true on detail refetch", async () => {
    const closeRequests: Array<{ request: Request; body: unknown }> = [];
    const listRequestedUrls: URL[] = [];
    const detailRequestedUrls: URL[] = [];
    let listGetCount = 0;
    let detailGetCount = 0;
    let failCloseFirst = true;

    const openPage1: ConsultationSummary = {
      ...MOCK_CONSULTATION_OPEN,
      id: "cons-open-page1",
      patient_display_name: "Соколов Игорь (ID-10)",
      status: "in_progress",
      outcome: null,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/consultations" && request.method === "GET") {
        listGetCount += 1;
        listRequestedUrls.push(url);
        const cursor = url.searchParams.get("cursor");
        if (cursor === "cur-page-2") {
          return jsonResponse({
            items: [MOCK_CONSULTATION_OPEN],
            next_cursor: null,
          });
        }
        return jsonResponse({
          items: [openPage1],
          next_cursor: "cur-page-2",
        });
      }
      if (
        url.pathname === "/api/v1/consultations/cons-open-page1" &&
        request.method === "GET"
      ) {
        detailRequestedUrls.push(url);
        return jsonResponse({
          consultation: openPage1,
          latest_draft: null,
          messages: [],
        });
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1" &&
        request.method === "GET"
      ) {
        detailGetCount += 1;
        detailRequestedUrls.push(url);
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1/messages" &&
        request.method === "POST"
      ) {
        return jsonResponse(
          {
            error: {
              code: "INVALID_STATE_TRANSITION",
              message: "consultation closed",
            },
          },
          409,
        );
      }
      if (
        url.pathname === "/api/v1/consultations/cons-1/close" &&
        request.method === "POST"
      ) {
        const body: unknown = await request.clone().json();
        closeRequests.push({ request, body });
        if (failCloseFirst) {
          failCloseFirst = false;
          return jsonResponse(
            { error: { code: "CONFLICT", message: "stale consultation" } },
            409,
          );
        }
        return jsonResponse({
          consultation: {
            ...MOCK_CONSULTATION_OPEN,
            status: "closed",
            outcome: "visit_required",
            closed_at: "2026-12-10T10:15:00Z",
          },
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/consultations");

    // Вкладка "Открытые" (allOpen) передаёт status=open на сервер и не показывает ложный EmptyState.
    expect(
      await screen.findByText("Соколов Игорь (ID-10)"),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(RU.consultations.emptyInboxTitle),
    ).not.toBeInTheDocument();
    expect(listRequestedUrls[0]?.searchParams.get("status")).toBe("open");

    const loadMoreBtn = screen.getByRole("button", {
      name: RU.common.loadMore,
    });
    await user.click(loadMoreBtn);

    const cons1Button = await screen.findByRole("button", {
      name: /Козлов Артём \(ID-01\)/,
    });
    expect(
      listRequestedUrls.some(
        (u) =>
          u.searchParams.get("status") === "open" &&
          u.searchParams.get("cursor") === "cur-page-2",
      ),
    ).toBe(true);

    await user.click(cons1Button);
    expect(await screen.findByText(XSS_PAYLOAD)).toBeInTheDocument();
    const cons1DetailUrlsBeforeRefetch = detailRequestedUrls.filter(
      (u) => u.pathname === "/api/v1/consultations/cons-1",
    );
    expect(cons1DetailUrlsBeforeRefetch).toHaveLength(1);
    expect(cons1DetailUrlsBeforeRefetch[0]?.searchParams.get("poll")).toBeNull();

    const textarea = screen.getByLabelText(RU.consultations.replyLabel);
    await user.type(textarea, "Необходимо прийти на очный осмотр");
    await user.click(
      screen.getByRole("button", { name: RU.consultations.sendButton }),
    );
    expect(
      await screen.findByText(RU.errors.INVALID_STATE_TRANSITION),
    ).toBeInTheDocument();
    expect(textarea).toHaveValue("Необходимо прийти на очный осмотр");

    // Закрытие с visit_required и пустой заметкой -> 409 оставляет диалог открытым и обновляет данные с poll=true.
    await user.click(
      screen.getByRole("button", { name: RU.consultations.closeButton }),
    );
    const dialog = await screen.findByRole("dialog");
    await user.selectOptions(
      within(dialog).getByLabelText(RU.consultations.outcomeLabel),
      "visit_required",
    );

    const listCountBefore409 = listGetCount;
    const detailCountBefore409 = detailGetCount;
    await user.click(
      within(dialog).getByRole("button", {
        name: RU.consultations.confirmCloseButton,
      }),
    );

    expect(
      await within(dialog).findByText(RU.errors.CONFLICT),
    ).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await waitFor(() => {
      expect(detailGetCount).toBeGreaterThan(detailCountBefore409);
      expect(listGetCount).toBeGreaterThan(listCountBefore409);
    });
    const cons1DetailUrlsAfterRefetch = detailRequestedUrls.filter(
      (u) => u.pathname === "/api/v1/consultations/cons-1",
    );
    expect(cons1DetailUrlsAfterRefetch.length).toBeGreaterThanOrEqual(2);
    expect(cons1DetailUrlsAfterRefetch[0]?.searchParams.get("poll")).toBeNull();
    expect(
      cons1DetailUrlsAfterRefetch
        .slice(1)
        .every((u) => u.searchParams.get("poll") === "true"),
    ).toBe(true);

    await user.click(
      within(dialog).getByRole("button", {
        name: RU.consultations.confirmCloseButton,
      }),
    );
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(closeRequests[1]?.body).toEqual({
      outcome: "visit_required",
      closing_note: null,
    });
  });

  it("filters by ?patient_id=, applies quick-reply templates without auto-send, creates consultation via Написать пациенту, and resets patient filter", async () => {
    const requestedUrls: URL[] = [];
    const createRequests: Array<{ request: Request; body: unknown }> = [];
    let hasCreatedCons = false;

    const createdConsultation: ConsultationSummary = {
      id: "cons-doc-1",
      patient_id: "pat-1",
      patient_display_name: "Козлов Артём (ID-01)",
      source: "button",
      status: "in_progress",
      created_at: "2026-12-10T13:00:00Z",
      sla_deadline_at: null,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/consultations" && request.method === "GET") {
        requestedUrls.push(url);
        const patientFilter = url.searchParams.get("patient_id");
        if (patientFilter === "pat-1") {
          return jsonResponse({
            items: hasCreatedCons
              ? [createdConsultation, MOCK_CONSULTATION_OPEN]
              : [MOCK_CONSULTATION_OPEN],
            next_cursor: null,
          });
        }
        return jsonResponse({
          items: [
            MOCK_CONSULTATION_OPEN,
            {
              ...MOCK_CONSULTATION_OPEN,
              id: "cons-other",
              patient_id: "pat-2",
              patient_display_name: "Беляева Наталья (ID-02)",
            },
          ],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-1") {
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      if (url.pathname === "/api/v1/consultations/cons-doc-1") {
        return jsonResponse({
          consultation: createdConsultation,
          latest_draft: null,
          messages: [],
        });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/consultations" &&
        request.method === "POST"
      ) {
        const body: unknown = await request.clone().json();
        createRequests.push({ request, body });
        hasCreatedCons = true;
        return jsonResponse({ consultation: createdConsultation }, 201);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/consultations?patient_id=pat-1");

    expect(await screen.findByText(XSS_PAYLOAD)).toBeInTheDocument();
    expect(
      screen.getByText(`${RU.consultations.patientFilterLabel}:`),
    ).toBeInTheDocument();
    expect(
      requestedUrls.some((u) => u.searchParams.get("patient_id") === "pat-1"),
    ).toBe(true);

    const quickReply = RU.consultations.quickReplies[0];
    await user.click(screen.getByRole("button", { name: quickReply.label }));
    expect(screen.getByLabelText(RU.consultations.replyLabel)).toHaveValue(
      quickReply.text,
    );

    await user.click(
      screen.getByRole("button", {
        name: RU.consultations.messagePatientButton,
      }),
    );
    await waitFor(() => {
      expect(createRequests).toHaveLength(1);
    });
    expect(createRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(createRequests[0]?.body).toEqual({});
    expect(
      await screen.findByText(RU.consultations.messagesEmpty),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", {
        name: RU.consultations.resetPatientFilter,
      }),
    );
    expect(
      await screen.findByText("Беляева Наталья (ID-02)"),
    ).toBeInTheDocument();
    expect(
      requestedUrls.some((u) => u.searchParams.get("patient_id") === null),
    ).toBe(true);
  });

  it("resets selectedId when navigating from pat-1 consultation to /consultations?patient_id=pat-2", async () => {
    const pat2Consultation: ConsultationSummary = {
      id: "cons-pat2",
      patient_id: "pat-2",
      patient_display_name: "Беляева Наталья (ID-02)",
      source: "button",
      status: "queued",
      created_at: "2026-12-10T14:00:00Z",
      sla_deadline_at: null,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/consultations" && request.method === "GET") {
        const patientFilter = url.searchParams.get("patient_id");
        if (patientFilter === "pat-2") {
          return jsonResponse({ items: [pat2Consultation], next_cursor: null });
        }
        return jsonResponse({
          items: [MOCK_CONSULTATION_OPEN],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-1") {
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      if (url.pathname === "/api/v1/consultations/cons-pat2") {
        return jsonResponse({
          consultation: pat2Consultation,
          latest_draft: null,
          messages: [
            {
              id: "msg-pat2-1",
              consultation_id: "cons-pat2",
              author: "patient",
              body: "Сообщение второго пациента",
              created_at: "2026-12-10T14:01:00Z",
              attachments: [],
            },
          ],
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp(
      "/consultations?patient_id=pat-1&consultation_id=cons-1",
      <TestConsultationNavButton
        to="/consultations?patient_id=pat-2"
        label="Перейти к pat-2"
      />,
    );

    expect(
      await screen.findByText(XSS_PAYLOAD, {}, { timeout: 3000 }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Перейти к pat-2" }));

    expect(
      await screen.findByText("Сообщение второго пациента"),
    ).toBeInTheDocument();
    expect(screen.queryByText(XSS_PAYLOAD)).not.toBeInTheDocument();
  });
});

describe("EscalationsPage", () => {
  it("switches status tabs, performs non-optimistic ack and empty-body close with CSRF, invalidates overview, and handles 409 error", async () => {
    const ackDeferred: { resolve: ((res: Response) => void) | null } = {
      resolve: null,
    };
    const ackCalls: Array<{ request: Request; bodyText: string }> = [];
    const closeCalls: Array<{ request: Request; bodyText: string }> = [];
    let overviewCalls = 0;
    let escalationsGetCalls = 0;
    let openItems: EscalationDetail[] = [MOCK_ESCALATION_OPEN];
    let ackItems: EscalationDetail[] = [MOCK_ESCALATION_ACK];
    let failCloseWith409 = false;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        overviewCalls += 1;
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/escalations" && request.method === "GET") {
        escalationsGetCalls += 1;
        const status = url.searchParams.get("status");
        if (status === "ack") {
          return jsonResponse({ items: ackItems, next_cursor: null });
        }
        if (status === "closed") {
          return jsonResponse({
            items: [MOCK_ESCALATION_CLOSED],
            next_cursor: null,
          });
        }
        return jsonResponse({ items: openItems, next_cursor: null });
      }
      if (
        url.pathname === "/api/v1/escalations/esc-1/ack" &&
        request.method === "POST"
      ) {
        const bodyText = await request.clone().text();
        ackCalls.push({ request, bodyText });
        return new Promise<Response>((resolve) => {
          ackDeferred.resolve = resolve;
        });
      }
      if (
        url.pathname === "/api/v1/escalations/esc-2/close" &&
        request.method === "POST"
      ) {
        const bodyText = await request.clone().text();
        closeCalls.push({ request, bodyText });
        if (failCloseWith409) {
          return jsonResponse(
            {
              error: {
                code: "INVALID_STATE_TRANSITION",
                message: "Already closed",
              },
            },
            409,
          );
        }
        ackItems = [];
        return jsonResponse({
          escalation: { ...MOCK_ESCALATION_ACK, status: "closed" },
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/escalations");

    expect(
      await screen.findByText(
        MOCK_ESCALATION_OPEN.patient_display_name ?? "",
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText("RF_FEVER_HIGH")).not.toBeInTheDocument();
    expect(screen.queryByText("ts-secret-open")).not.toBeInTheDocument();
    expect(
      screen.getByText(`${RU.escalations.contextLabels.trigger}:`),
    ).toBeInTheDocument();
    expect(screen.getByText(RU.triageTrigger.metric)).toBeInTheDocument();
    expect(
      screen.getByText(RU.escalationStatusSingular.open),
    ).toBeInTheDocument();
    expectNoForbiddenUiJargon(document.body.textContent);

    const overviewCallsBeforeAck = overviewCalls;

    // Неоптимистичный ack: карточка остаётся видимой до ответа сервера.
    await user.click(
      screen.getByRole("button", { name: RU.escalations.ackButton }),
    );
    await waitFor(() => {
      expect(ackDeferred.resolve).not.toBeNull();
    });
    expect(screen.getByText(RU.triageTrigger.metric)).toBeInTheDocument();
    expect(ackCalls[0]?.request.headers.get("X-CSRF-Token")).toBe(CSRF_TOKEN);
    expect(ackCalls[0]?.bodyText).toBe("");

    openItems = [];
    await act(async () => {
      ackDeferred.resolve?.(
        jsonResponse({
          escalation: { ...MOCK_ESCALATION_OPEN, status: "ack" },
        }),
      );
      await Promise.resolve();
    });

    expect(
      await screen.findByText(RU.escalations.emptyTitle),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(overviewCalls).toBeGreaterThan(overviewCallsBeforeAck);
    });

    // Вкладка "В работе": проверяем 409 ошибку (с refetch списка) и затем успешное закрытие без тела запроса.
    await user.click(screen.getByRole("tab", { name: RU.escalationStatus.ack }));
    expect(await screen.findByText(RU.triageTrigger.checkin)).toBeInTheDocument();
    expect(screen.queryByText("RF_PAIN_SPIKE")).not.toBeInTheDocument();

    const escalationsGetsBefore409 = escalationsGetCalls;
    failCloseWith409 = true;
    await user.click(
      screen.getByRole("button", { name: RU.escalations.closeButton }),
    );
    expect(
      await screen.findByText(RU.errors.INVALID_STATE_TRANSITION),
    ).toBeInTheDocument();
    expect(screen.queryByText("Already closed")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(escalationsGetCalls).toBeGreaterThan(escalationsGetsBefore409);
    });

    failCloseWith409 = false;
    await user.click(
      screen.getByRole("button", { name: RU.escalations.closeButton }),
    );
    await waitFor(() => {
      expect(closeCalls).toHaveLength(2);
    });
    expect(closeCalls[1]?.request.headers.get("X-CSRF-Token")).toBe(CSRF_TOKEN);
    expect(closeCalls[1]?.bodyText).toBe("");

    await user.click(
      screen.getByRole("tab", { name: RU.escalationStatus.closed }),
    );
    const missedLabel = await screen.findByText(
      `${RU.escalations.contextLabels.missed_count}:`,
    );
    expect(missedLabel).toBeInTheDocument();
    const missedRow = missedLabel.closest("div");
    expect(missedRow).not.toBeNull();
    if (missedRow) {
      expect(within(missedRow).getByText("3")).toBeInTheDocument();
    }
    expect(screen.queryByText("RF_MISS_STREAK")).not.toBeInTheDocument();
    expect(screen.queryByText("occ-secret-closed")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: RU.escalations.ackButton }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: RU.escalations.closeButton }),
    ).not.toBeInTheDocument();
  });

  it("supports 1-click Открыть консультацию for linked escalations and Написать пациенту when unlinked", async () => {
    const createRequests: Array<{ request: Request; body: unknown }> = [];
    const linkedEsc: EscalationDetail = {
      ...MOCK_ESCALATION_OPEN,
      id: "esc-linked",
      linked_consultation_id: "cons-1",
    };
    const unlinkedEsc: EscalationDetail = {
      ...MOCK_ESCALATION_OPEN,
      id: "esc-unlinked",
      patient_id: "pat-2",
      patient_display_name: "Беляева Наталья (ID-02)",
      linked_consultation_id: null,
    };

    const createdCons: ConsultationSummary = {
      id: "cons-from-esc",
      patient_id: "pat-2",
      patient_display_name: "Беляева Наталья (ID-02)",
      source: "button",
      status: "in_progress",
      created_at: "2026-12-10T14:00:00Z",
      sla_deadline_at: null,
    };

    const currentItems: EscalationDetail[] = [linkedEsc, unlinkedEsc];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/escalations" && request.method === "GET") {
        return jsonResponse({ items: currentItems, next_cursor: null });
      }
      if (
        url.pathname === "/api/v1/patients/pat-2/consultations" &&
        request.method === "POST"
      ) {
        const body: unknown = await request.clone().json();
        createRequests.push({ request, body });
        return jsonResponse({ consultation: createdCons }, 201);
      }
      if (url.pathname === "/api/v1/consultations" && request.method === "GET") {
        const patientFilter = url.searchParams.get("patient_id");
        if (patientFilter === "pat-2") {
          return jsonResponse({ items: [createdCons], next_cursor: null });
        }
        return jsonResponse({
          items: [MOCK_CONSULTATION_OPEN],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-1") {
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      if (url.pathname === "/api/v1/consultations/cons-from-esc") {
        return jsonResponse({
          consultation: createdCons,
          latest_draft: null,
          messages: [],
        });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/escalations");

    const openLink = await screen.findByRole("link", {
      name: RU.escalations.openConsultation,
    });
    expect(openLink).toHaveAttribute(
      "href",
      "/consultations?patient_id=pat-1&consultation_id=cons-1",
    );

    const msgButton = screen.getByRole("button", {
      name: RU.escalations.messagePatient,
    });
    await user.click(msgButton);

    await waitFor(() => {
      expect(createRequests).toHaveLength(1);
    });
    expect(createRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(createRequests[0]?.body).toEqual({ escalation_id: "esc-unlinked" });
    expect(
      await screen.findByRole("heading", { name: RU.routes.consultations.title }),
    ).toBeInTheDocument();
    expect(
      await screen.findByText(RU.consultations.messagesEmpty),
    ).toBeInTheDocument();
  });

  it("navigates directly to linked consultation on Открыть консультацию click", async () => {
    const linkedEsc: EscalationDetail = {
      ...MOCK_ESCALATION_OPEN,
      id: "esc-linked-click",
      linked_consultation_id: "cons-1",
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/escalations") {
        return jsonResponse({ items: [linkedEsc], next_cursor: null });
      }
      if (url.pathname === "/api/v1/consultations") {
        return jsonResponse({
          items: [MOCK_CONSULTATION_OPEN],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-1") {
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/escalations");

    const openLink = await screen.findByRole("link", {
      name: RU.escalations.openConsultation,
    });
    await user.click(openLink);

    expect(await screen.findByText(XSS_PAYLOAD)).toBeInTheDocument();
    expect(
      screen.getByText(`${RU.consultations.patientFilterLabel}:`),
    ).toBeInTheDocument();
  });

  it("resolves patient display name in ?patient_id= banner even when the active escalations tab has 0 items", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = getUrl(asRequest(input));
      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      if (url.pathname === "/api/v1/escalations") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (url.pathname === "/api/v1/patients/pat-empty") {
        return jsonResponse({
          patient: {
            id: "pat-empty",
            pseudo_id: "pseudo-empty",
            display_name: "Захарова Оксана (ID-09)",
            status: "active",
            timezone: "Europe/Moscow",
            quiet_hours: null,
            show_med_names: false,
            telegram_connected: true,
            adherence_7d: 0.9,
            open_escalations: 0,
            open_consultations: 0,
            created_at: "2026-12-01T10:00:00Z",
          },
          active_plan: null,
          adherence_summary: {
            period_days: 30,
            adherence_rate: 0.9,
            on_time_rate: 0.9,
            taken: 9,
            skipped: 0,
            missed: 1,
          },
          recent_metrics: [],
          recent_checkins: [],
          recent_triage: [],
          open_escalations: [],
          dose_log: [],
        });
      }
      return jsonResponse({}, 404);
    });

    renderApp("/escalations?patient_id=pat-empty");

    expect(
      await screen.findByText("Захарова Оксана (ID-09)", {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.getByText(RU.escalations.emptyTitle)).toBeInTheDocument();
  });
});

describe("DashboardPage", () => {
  it("renders 5 KPIs, switches period 30 -> 7 with charts and empty states without Recharts warnings, and exports CSV with error handling", async () => {
    const consoleErrorSpy = vi
      .spyOn(console, "error")
      .mockImplementation(() => {});
    const consoleWarnSpy = vi
      .spyOn(console, "warn")
      .mockImplementation(() => {});
    let downloadedFilename: string | null = null;
    const anchorClickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        downloadedFilename = this.download;
      });

    const originalCreateObjectURL = URL.createObjectURL;
    const originalRevokeObjectURL = URL.revokeObjectURL;
    const createObjectUrlMock = vi.fn(() => "blob:synthetic-csv");
    const revokeObjectUrlMock = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      writable: true,
      value: createObjectUrlMock,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      writable: true,
      value: revokeObjectUrlMock,
    });

    const csvRequestedUrls: URL[] = [];
    let failCsv = false;

    try {
      vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
        const url = getUrl(asRequest(input));
        if (url.pathname === "/api/v1/auth/me") {
          return jsonResponse(MOCK_ME);
        }
        if (url.pathname === "/api/v1/metrics/overview") {
          const days = url.searchParams.get("days");
          if (days === "7") {
            return jsonResponse(MOCK_OVERVIEW_7);
          }
          return jsonResponse(MOCK_OVERVIEW_30);
        }
        if (url.pathname === "/api/v1/metrics/export.csv") {
          csvRequestedUrls.push(url);
          if (failCsv) {
            return jsonResponse(
              { error: { code: "INTERNAL_ERROR", message: "csv failed" } },
              500,
            );
          }
          return new Response("patient_pseudo_id,adherence_rate\np1,0.91\n", {
            status: 200,
            headers: { "Content-Type": "text/csv; charset=utf-8" },
          });
        }
        return jsonResponse({}, 404);
      });

      const user = userEvent.setup();
      renderApp("/dashboard");

      expect(
        await screen.findByText("88%", {}, { timeout: 3000 }),
      ).toBeInTheDocument();
      expectNoForbiddenUiJargon(document.body.textContent);
      expect(screen.getByText("82%")).toBeInTheDocument();
      expect(screen.getByText("99%")).toBeInTheDocument();
      expect(screen.getByText("74%")).toBeInTheDocument();
      expect(screen.getByText("14,5 мин")).toBeInTheDocument();
      expect(
        screen.getByText(RU.dashboard.adherenceChartTitle),
      ).toBeInTheDocument();
      expect(
        screen.getByText(RU.dashboard.escalationsChartTitle),
      ).toBeInTheDocument();
      expect(
        screen.queryByText(RU.dashboard.adherenceChartEmptyTitle),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText(RU.dashboard.escalationsChartEmptyTitle),
      ).not.toBeInTheDocument();

      await user.click(
        screen.getByRole("button", { name: RU.dashboard.period7 }),
      );
      expect(await screen.findByText("91%")).toBeInTheDocument();
      expect(screen.getByText("100%")).toBeInTheDocument();
      expect(
        screen.getByText(RU.dashboard.adherenceChartEmptyTitle),
      ).toBeInTheDocument();
      expect(
        screen.getByText(RU.dashboard.escalationsChartEmptyTitle),
      ).toBeInTheDocument();

      await user.click(
        screen.getByRole("button", { name: RU.dashboard.downloadCsv }),
      );
      await waitFor(() => {
        expect(csvRequestedUrls).toHaveLength(1);
      });
      expect(csvRequestedUrls[0]?.searchParams.get("days")).toBe("7");
      expect(createObjectUrlMock).toHaveBeenCalledTimes(1);
      expect(anchorClickSpy).toHaveBeenCalledTimes(1);
      expect(downloadedFilename).toBe("adherence_metrics.csv");
      expect(revokeObjectUrlMock).toHaveBeenCalledWith("blob:synthetic-csv");

      failCsv = true;
      await user.click(
        screen.getByRole("button", { name: RU.dashboard.downloadCsv }),
      );
      expect(
        await screen.findByText(RU.dashboard.csvError),
      ).toBeInTheDocument();
      expect(screen.queryByText("csv failed")).not.toBeInTheDocument();

      const rechartsMessages = [
        ...consoleErrorSpy.mock.calls,
        ...consoleWarnSpy.mock.calls,
      ]
        .map((args) => args.map(String).join(" "))
        .filter((msg) => msg.toLowerCase().includes("recharts") || msg.includes("width(0)"));
      expect(rechartsMessages).toHaveLength(0);
    } finally {
      Object.defineProperty(URL, "createObjectURL", {
        configurable: true,
        writable: true,
        value: originalCreateObjectURL,
      });
      Object.defineProperty(URL, "revokeObjectURL", {
        configurable: true,
        writable: true,
        value: originalRevokeObjectURL,
      });
    }
  });

  it("renders error state on GET /metrics/overview 500 and recovers on retry", async () => {
    let shouldFail = true;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = getUrl(asRequest(input));
      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        if (shouldFail) {
          return jsonResponse(
            { error: { code: "INTERNAL_ERROR", message: "metrics db error" } },
            500,
          );
        }
        return jsonResponse(MOCK_OVERVIEW_30);
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/dashboard");

    expect(await screen.findByText(RU.dashboard.loadError)).toBeInTheDocument();
    expect(screen.queryByText("metrics db error")).not.toBeInTheDocument();

    shouldFail = false;
    await user.click(screen.getByRole("button", { name: RU.common.retry }));

    expect(await screen.findByText("88%")).toBeInTheDocument();
    expect(screen.getByText("14,5 мин")).toBeInTheDocument();
  });
});

describe("stripLlmDisclaimerPrefix and consultation path route", () => {
  it("strips only a single leading AI disclaimer prefix and preserves edge cases", () => {
    expect(stripLlmDisclaimerPrefix("")).toBe("");
    expect(stripLlmDisclaimerPrefix("Подготовлено ИИ (черновик).")).toBe("");
    expect(
      stripLlmDisclaimerPrefix("Подготовлено ИИ (черновик).\n\n   "),
    ).toBe("");
    expect(stripLlmDisclaimerPrefix("Подготовлено ИИ.")).toBe("");
    expect(
      stripLlmDisclaimerPrefix(
        "Подготовлено ИИ (черновик).\n\nЗдравствуйте!",
      ),
    ).toBe("Здравствуйте!");
    expect(
      stripLlmDisclaimerPrefix("Подготовлено ИИ.\n\nПриверженность 80%."),
    ).toBe("Приверженность 80%.");

    const midText = "Примечание врача: Подготовлено ИИ (черновик).\nТекст";
    expect(stripLlmDisclaimerPrefix(midText)).toBe(midText);
    expect(
      stripLlmDisclaimerPrefix(
        "Подготовлено ИИ (черновик).\n\nПодготовлено ИИ (черновик).\nВторая строка",
      ),
    ).toBe("Подготовлено ИИ (черновик).\nВторая строка");
    expect(stripLlmDisclaimerPrefix("Обычный текст ответа")).toBe(
      "Обычный текст ответа",
    );
  });

  it("maps escalation context source and delivery error_code values to Russian labels", () => {
    const sources: ReadonlyArray<string> = ["system", "protocol", "both"];
    for (const source of sources) {
      const entries = getEscalationContextEntries({ source });
      expect(entries).toHaveLength(1);
      expect(entries[0]?.value).toBe(RU.escalations.contextSources[source]);
      expect(entries[0]?.value).not.toBe(source);
    }

    const errorCodes: ReadonlyArray<string> = [
      "TG_400",
      "TG_403",
      "TG_409",
      "TG_429",
      "TG_NETWORK",
      "TG_5xx",
      "UNEXPECTED_DELIVERY_ERROR",
    ];
    for (const errorCode of errorCodes) {
      const entries = getEscalationContextEntries({ error_code: errorCode });
      expect(entries).toHaveLength(1);
      expect(entries[0]?.value).toBe(RU.escalations.contextErrorCodes[errorCode]);
      expect(entries[0]?.value).not.toBe(errorCode);
    }

    const tg502Entries = getEscalationContextEntries({ error_code: "TG_502" });
    expect(tg502Entries).toHaveLength(1);
    expect(tg502Entries[0]?.value).toBe(RU.escalations.contextErrorCodes.TG_5xx);
  });

  it("opens consultation detail on /consultations/:consultationId path route without redirecting", async () => {
    const detailRequests: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);
      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME);
      }
      if (url.pathname === "/api/v1/consultations") {
        return jsonResponse({
          items: [MOCK_CONSULTATION_OPEN],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-1") {
        detailRequests.push(url.pathname);
        return jsonResponse(MOCK_CONSULTATION_DETAIL);
      }
      return jsonResponse({}, 404);
    });

    renderApp("/consultations/cons-1");

    expect(
      await screen.findByText(XSS_PAYLOAD, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(detailRequests).toContain("/api/v1/consultations/cons-1");
    expect(
      screen.getByRole("heading", { name: RU.routes.consultations.title }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: RU.routes.patients.title }),
    ).not.toBeInTheDocument();
  });
});
