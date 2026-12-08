import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { LlmArtifactResponse } from "../hooks/useClinicalWork";
import type { PatientSummary } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  formatMetricOptionLabel,
  formatMetricRange,
  formatMetricValueWithUnit,
} from "../lib/clinical";
import {
  CSRF_TOKEN,
  MOCK_ME_LLM_OFF,
  MOCK_ME_LLM_ON,
  MOCK_OVERVIEW,
  MOCK_PATIENT_DETAIL,
  PATIENT_1,
  TRIAGE_URGENT,
  asRequest,
  expectNoForbiddenUiJargon,
  getUrl,
  jsonResponse,
  renderApp,
} from "./fixtures/planFixtures";

describe("PatientDetailPage and L4 summary", () => {
  it("renders KPIs, metrics, check-ins, triage rule_ids, non-optimistic pause/invite with CSRF, and L4 polling states", async () => {
    let planStatus: "active" | "paused" = "active";
    const pauseDeferred: { resolve: ((res: Response) => void) | null } = {
      resolve: null,
    };
    const pauseRequests: Array<{ request: Request; body: unknown }> = [];
    const inviteRequests: Request[] = [];
    const summaryRequests: Request[] = [];
    const metricRequests: URL[] = [];

    let pollMode: "ready" | "blocked_by_gate" | "validator_fallback" | "failed" =
      "ready";
    let readyPollCount = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1" && request.method === "GET") {
        return jsonResponse({
          ...MOCK_PATIENT_DETAIL,
          active_plan: MOCK_PATIENT_DETAIL.active_plan
            ? { ...MOCK_PATIENT_DETAIL.active_plan, status: planStatus }
            : null,
        });
      }
      if (url.pathname === "/api/v1/patients/pat-1/metrics") {
        metricRequests.push(url);
        const metricKey = url.searchParams.get("metric_key");
        return jsonResponse({
          definitions: [
            {
              id: "md-1",
              key: "temp_c",
              title: "Температура тела",
              unit: "°C",
              min_value: 35.5,
              max_value: 37.5,
            },
            {
              id: "md-2",
              key: "bp_sys",
              title: "Систолическое АД",
              unit: "мм рт. ст.",
              min_value: 100,
              max_value: 135,
            },
          ],
          entries:
            metricKey === "bp_sys" ? [] : MOCK_PATIENT_DETAIL.recent_metrics,
        });
      }
      if (url.pathname === "/api/v1/patients/pat-1/triage") {
        return jsonResponse({ items: [TRIAGE_URGENT], next_cursor: null });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/pause" &&
        request.method === "POST"
      ) {
        const body: unknown = await request.clone().json();
        pauseRequests.push({ request, body });
        return new Promise<Response>((resolve) => {
          pauseDeferred.resolve = resolve;
        });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/invites" &&
        request.method === "POST"
      ) {
        inviteRequests.push(request);
        return jsonResponse(
          {
            invite_url: "https://t.me/adherence_demo_bot?start=inv_reissued",
            expires_at: "2026-12-15T10:00:00Z",
          },
          201,
        );
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/llm-summary" &&
        request.method === "POST"
      ) {
        summaryRequests.push(request);
        return jsonResponse(
          { artifact_id: `art-${pollMode}`, status: "pending" },
          202,
        );
      }
      if (url.pathname.startsWith("/api/v1/llm-artifacts/")) {
        const base: Omit<LlmArtifactResponse, "status" | "content"> = {
          id: url.pathname.split("/").pop() ?? "art-1",
          role: "L4_summary",
          provider: "fake",
          prompt_version: "l4_summary_v1",
          created_at: "2026-12-10T12:00:00Z",
          validator_passed: true,
        };
        if (pollMode === "ready") {
          readyPollCount += 1;
          if (readyPollCount === 1) {
            return jsonResponse({ ...base, status: "pending", content: null });
          }
          return jsonResponse({
            ...base,
            status: "ready",
            content:
              "Подготовлено ИИ.\n\nПриверженность 80%, зафиксирован эпизод лихорадки.",
          });
        }
        if (pollMode === "blocked_by_gate") {
          return jsonResponse({
            ...base,
            status: "blocked_by_gate",
            content: null,
          });
        }
        if (pollMode === "validator_fallback") {
          return jsonResponse({
            ...base,
            status: "validator_fallback",
            validator_passed: false,
            content: "Сверьте данные в журнале триажа.",
          });
        }
        return jsonResponse({ ...base, status: "failed", content: null });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1");

    expect(
      await screen.findByRole(
        "heading",
        { name: PATIENT_1.display_name },
        { timeout: 10000 },
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("80%")).toBeInTheDocument();

    const adherenceLabel = screen.getByText(
      new RegExp(`^${RU.patientDetail.kpiAdherencePrefix}`),
    );
    const kpiSection = adherenceLabel.closest("section");
    expect(kpiSection).not.toBeNull();
    if (kpiSection) {
      const takenCard = within(kpiSection)
        .getByText(RU.patientDetail.kpiTaken)
        .closest("div");
      expect(takenCard).not.toBeNull();
      if (takenCard) {
        expect(within(takenCard).getByText("12")).toBeInTheDocument();
      }
      const missedCard = within(kpiSection)
        .getByText(RU.patientDetail.kpiMissed)
        .closest("div");
      expect(RU.patientDetail.kpiMissed).toBe("Не отмечено");
      expect(RU.patientDetail.kpiMissed).toBe(RU.doseStatus.missed);
      expect(missedCard).not.toBeNull();
      if (missedCard) {
        expect(within(missedCard).getByText("2")).toBeInTheDocument();
      }
      const skippedCard = within(kpiSection)
        .getByText(RU.patientDetail.kpiSkipped)
        .closest("div");
      expect(RU.patientDetail.kpiSkipped).toBe("Пропущено");
      expect(RU.patientDetail.kpiSkipped).toBe(RU.doseStatus.skipped);
      expect(skippedCard).not.toBeNull();
      if (skippedCard) {
        expect(within(skippedCard).getByText("1")).toBeInTheDocument();
      }
    }

    expect(screen.queryByText(PATIENT_1.pseudo_id)).not.toBeInTheDocument();
    expect(screen.queryByText(/pseudo-1111/)).not.toBeInTheDocument();
    expect(screen.queryByText("RF_FEVER_HIGH")).not.toBeInTheDocument();
    expect(screen.queryByText("RF_WOUND_BLEED")).not.toBeInTheDocument();
    expect(screen.queryByText("chk-def-1")).not.toBeInTheDocument();
    expect(screen.getByText("Ежедневный опрос")).toBeInTheDocument();
    expect(
      screen.getByText(new RegExp(`^${RU.patientDetail.metricNormalRange}`)),
    ).toBeInTheDocument();
    expect(RU.patientDetail.metricNormalRange).toBe("Диапазон ввода:");
    expect(
      screen.getByText(RU.patientDetail.telegramConnectedBadge),
    ).toBeInTheDocument();
    expect(screen.getByText(RU.triage.urgent)).toBeInTheDocument();
    expectNoForbiddenUiJargon(document.body.textContent);

    // Переключаем показатель на пустой: отображается EmptyState и уходит metric_key=bp_sys.
    await user.selectOptions(
      screen.getByLabelText(RU.patientDetail.metricSelectLabel),
      "bp_sys",
    );
    expect(
      await screen.findByText(RU.patientDetail.metricsEmptyTitle),
    ).toBeInTheDocument();
    expect(
      metricRequests.some((u) => u.searchParams.get("metric_key") === "bp_sys"),
    ).toBe(true);

    // Неоптимистичная пауза плана: пока запрос висит, статус остаётся активным.
    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.pausePlan }),
    );
    await waitFor(() => {
      expect(pauseDeferred.resolve).not.toBeNull();
    });
    expect(
      screen.queryByRole("button", { name: RU.patientDetail.resumePlan }),
    ).not.toBeInTheDocument();
    expect(pauseRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(pauseRequests[0]?.body).toEqual({ paused: true });

    planStatus = "paused";
    await act(async () => {
      pauseDeferred.resolve?.(jsonResponse({ status: "paused" }));
      await Promise.resolve();
    });

    expect(
      await screen.findByRole("button", { name: RU.patientDetail.resumePlan }),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.reissueInvite }),
    );
    const inviteDialog = await screen.findByRole("dialog");
    expect(
      within(inviteDialog).getByLabelText(RU.patientDetail.inviteUrlLabel),
    ).toHaveValue("https://t.me/adherence_demo_bot?start=inv_reissued");
    expect(inviteRequests[0]?.headers.get("X-CSRF-Token")).toBe(CSRF_TOKEN);
    await user.keyboard("{Escape}");

    // Сводка перед приёмом: pending -> ready + бейдж "Подготовлено ИИ" без дублирования префикса в теле, нейтральная иконка.
    const summaryBtn = screen.getByRole("button", {
      name: RU.patientDetail.llmButton,
    });
    expect(summaryBtn.querySelector(".lucide-file-text")).not.toBeNull();
    expect(
      document.querySelector(`.lucide-${"spar"}${"kles"}`),
    ).toBeNull();
    await user.click(summaryBtn);
    expect(
      await screen.findByText(RU.llm.aiPreparedBadge, {}, { timeout: 5000 }),
    ).toBeInTheDocument();
    expect(screen.getAllByText(RU.llm.aiPreparedBadge)).toHaveLength(1);
    expect(screen.getByText(RU.llm.summaryDisclaimer)).toBeInTheDocument();
    const summaryParagraph = screen.getByText(
      "Приверженность 80%, зафиксирован эпизод лихорадки.",
    );
    expect(summaryParagraph).toBeInTheDocument();
    expect(summaryParagraph.textContent?.startsWith("Подготовлено ИИ.")).toBe(
      false,
    );
    expect(summaryRequests[0]?.headers.get("X-CSRF-Token")).toBe(CSRF_TOKEN);

    pollMode = "blocked_by_gate";
    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.llmButton }),
    );
    expect(
      await screen.findByText(RU.llm.blockedByGate),
    ).toBeInTheDocument();

    pollMode = "validator_fallback";
    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.llmButton }),
    );
    expect(
      await screen.findByText(RU.llm.validatorFallback),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Сверьте данные в журнале триажа."),
    ).toBeInTheDocument();

    pollMode = "failed";
    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.llmButton }),
    );
    expect(await screen.findByText(RU.llm.failed)).toBeInTheDocument();
  }, 15000);

  it("disables L4 summary button with Russian explanation when global_llm_enabled is false", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = getUrl(asRequest(input));
      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_OFF);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse(MOCK_PATIENT_DETAIL);
      }
      if (url.pathname === "/api/v1/patients/pat-1/metrics") {
        return jsonResponse({ definitions: [], entries: [] });
      }
      if (url.pathname === "/api/v1/patients/pat-1/triage") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });

    renderApp("/patients/pat-1");

    const llmBtn = await screen.findByRole("button", {
      name: RU.patientDetail.llmButton,
    });
    expect(llmBtn).toBeDisabled();
    expect(screen.getByText(RU.llm.disabledGlobal)).toBeInTheDocument();
  });

  it("shows Russian error alerts for 409 CONSENT_REQUIRED invite reissue and 409/500 plan pause without mutating status", async () => {
    let pauseAttempt = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1" && request.method === "GET") {
        return jsonResponse(MOCK_PATIENT_DETAIL);
      }
      if (url.pathname === "/api/v1/patients/pat-1/metrics") {
        return jsonResponse({ definitions: [], entries: [] });
      }
      if (url.pathname === "/api/v1/patients/pat-1/triage") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/invites" &&
        request.method === "POST"
      ) {
        return jsonResponse(
          {
            error: {
              code: "CONSENT_REQUIRED",
              message: "patient withdrew consent",
            },
          },
          409,
        );
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/pause" &&
        request.method === "POST"
      ) {
        pauseAttempt += 1;
        if (pauseAttempt === 1) {
          return jsonResponse(
            {
              error: {
                code: "INVALID_STATE_TRANSITION",
                message: "cannot pause now",
              },
            },
            409,
          );
        }
        return jsonResponse(
          { error: { code: "INTERNAL_ERROR", message: "db timeout" } },
          500,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1");

    expect(
      await screen.findByRole(
        "heading",
        { name: PATIENT_1.display_name },
        { timeout: 10000 },
      ),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.reissueInvite }),
    );
    expect(
      await screen.findByText(RU.errors.CONSENT_REQUIRED),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("patient withdrew consent"),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    // 409 и 500 при паузе сохраняют исходный статус плана (кнопка «Поставить на паузу»).
    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.pausePlan }),
    );
    expect(
      await screen.findByText(RU.errors.INVALID_STATE_TRANSITION),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: RU.patientDetail.pausePlan }),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.pausePlan }),
    );
    expect(
      await screen.findByText(RU.patientDetail.pauseError),
    ).toBeInTheDocument();
    expect(screen.queryByText("db timeout")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: RU.patientDetail.pausePlan }),
    ).toBeInTheDocument();
  }, 15000);

  it("supports EditPatientModal PATCH, complete plan confirmation, expandable check-in answers, 14-day dose log, Telegram badges, and consultation navigation", async () => {
    let currentPatient: PatientSummary = {
      ...PATIENT_1,
      telegram_connected: false,
      status: "invited",
    };
    let currentPlanStatus: "active" | "paused" | "completed" = "active";
    const patchRequests: Array<{ request: Request; body: unknown }> = [];
    const completeRequests: Request[] = [];
    const createConsRequests: Array<{ request: Request; body: unknown }> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1" && request.method === "GET") {
        return jsonResponse({
          ...MOCK_PATIENT_DETAIL,
          patient: currentPatient,
          active_plan: MOCK_PATIENT_DETAIL.active_plan
            ? { ...MOCK_PATIENT_DETAIL.active_plan, status: currentPlanStatus }
            : null,
        });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1" &&
        request.method === "PATCH"
      ) {
        const body: unknown = await request.clone().json();
        patchRequests.push({ request, body });
        currentPatient = {
          ...currentPatient,
          display_name: "Козлов А.А. (обновлён)",
          timezone: "Asia/Yekaterinburg",
          quiet_hours: { start: "22:30", end: "07:30" },
        };
        return jsonResponse(currentPatient);
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/complete" &&
        request.method === "POST"
      ) {
        completeRequests.push(request);
        currentPlanStatus = "completed";
        return jsonResponse({ status: "completed", cancelled_occurrences: 4 });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/consultations" &&
        request.method === "POST"
      ) {
        const body: unknown = await request.clone().json();
        createConsRequests.push({ request, body });
        return jsonResponse(
          {
            consultation: {
              id: "cons-from-card",
              patient_id: "pat-1",
              patient_display_name: currentPatient.display_name,
              source: "button",
              status: "in_progress",
              created_at: "2026-12-10T15:00:00Z",
              sla_deadline_at: null,
            },
          },
          201,
        );
      }
      if (url.pathname === "/api/v1/consultations") {
        return jsonResponse({
          items: [
            {
              id: "cons-from-card",
              patient_id: "pat-1",
              patient_display_name: currentPatient.display_name,
              source: "button",
              status: "in_progress",
              created_at: "2026-12-10T15:00:00Z",
              sla_deadline_at: null,
            },
          ],
          next_cursor: null,
        });
      }
      if (url.pathname === "/api/v1/consultations/cons-from-card") {
        return jsonResponse({
          consultation: {
            id: "cons-from-card",
            patient_id: "pat-1",
            patient_display_name: currentPatient.display_name,
            source: "button",
            status: "in_progress",
            created_at: "2026-12-10T15:00:00Z",
            sla_deadline_at: null,
          },
          latest_draft: null,
          messages: [],
        });
      }
      if (url.pathname === "/api/v1/patients/pat-1/metrics") {
        return jsonResponse({ definitions: [], entries: [] });
      }
      if (url.pathname === "/api/v1/patients/pat-1/triage") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1");

    expect(
      await screen.findByText(RU.patientDetail.telegramDisconnectedBadge),
    ).toBeInTheDocument();

    const openConsLink = screen.getByRole("link", {
      name: RU.patientDetail.openConsultations,
    });
    expect(openConsLink).toHaveAttribute(
      "href",
      "/consultations?patient_id=pat-1",
    );

    const doseLogHeading = screen.getByText(RU.patientDetail.doseLogTitle);
    expect(doseLogHeading).toBeInTheDocument();
    const doseLogCard = doseLogHeading.closest("div")?.parentElement;
    expect(doseLogCard).not.toBeNull();
    if (doseLogCard) {
      const doseLogTable = within(doseLogCard).getByRole("table");
      expect(
        within(doseLogTable).getByText("Препарат А (вечер)"),
      ).toBeInTheDocument();
      expect(
        within(doseLogTable).getByText(RU.doseStatus.skipped),
      ).toBeInTheDocument();
      expect(
        within(doseLogTable).getByText(RU.skipReason.side_effect),
      ).toBeInTheDocument();
      expect(
        within(doseLogTable).getByText(RU.doseStatus.snoozed),
      ).toBeInTheDocument();
      expect(
        within(doseLogTable).getByText(
          `${RU.patientDetail.doseSnoozeCountPrefix} 2`,
        ),
      ).toBeInTheDocument();
      expect(
        within(doseLogTable).getByText(RU.doseStatus.missed),
      ).toBeInTheDocument();
    }

    const expandBtn = screen.getByRole("button", {
      name: RU.patientDetail.checkinShowAnswers,
    });
    expect(expandBtn).toHaveAttribute("aria-expanded", "false");
    await user.click(expandBtn);
    expect(
      screen.getByRole("button", { name: RU.patientDetail.checkinHideAnswers }),
    ).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByText("Оцените уровень боли (0–10):"),
    ).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument();
    expect(screen.getByText("Есть ли температура?:")).toBeInTheDocument();
    expect(screen.getByText("Нет")).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.checkinHideAnswers }),
    );
    expect(
      screen.queryByText("Оцените уровень боли (0–10):"),
    ).not.toBeInTheDocument();

    // Редактирование профиля пациента: проверка одинаковых тихих часов и успешный PATCH.
    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.editPatient }),
    );
    const editDialog = await screen.findByRole("dialog");
    const nameInput = within(editDialog).getByLabelText(
      RU.patients.displayNameLabel,
    );
    const startInput = within(editDialog).getByLabelText(
      RU.patients.quietHoursStartLabel,
    );
    const endInput = within(editDialog).getByLabelText(
      RU.patients.quietHoursEndLabel,
    );

    await user.clear(endInput);
    await user.type(endInput, "22:00");
    await user.click(
      within(editDialog).getByRole("button", { name: RU.editPatient.saveSubmit }),
    );
    expect(
      await within(editDialog).findByText(RU.editPatient.quietHoursSameError),
    ).toBeInTheDocument();
    expect(patchRequests).toHaveLength(0);

    await user.clear(nameInput);
    await user.type(nameInput, "Козлов А.А. (обновлён)");
    await user.selectOptions(
      within(editDialog).getByLabelText(RU.patients.timezoneLabel),
      "Asia/Yekaterinburg",
    );
    await user.clear(startInput);
    await user.type(startInput, "22:30");
    await user.clear(endInput);
    await user.type(endInput, "07:30");
    await user.click(
      within(editDialog).getByRole("button", { name: RU.editPatient.saveSubmit }),
    );

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(patchRequests).toHaveLength(1);
    expect(patchRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(patchRequests[0]?.body).toEqual({
      display_name: "Козлов А.А. (обновлён)",
      timezone: "Asia/Yekaterinburg",
      quiet_hours: { start: "22:30", end: "07:30" },
    });
    expect(
      await screen.findByRole("heading", { name: "Козлов А.А. (обновлён)" }),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.completePlan }),
    );
    const completeDialog = await screen.findByRole("dialog");
    expect(
      within(completeDialog).getByText(RU.patientDetail.completePlanTitle),
    ).toBeInTheDocument();
    await user.click(
      within(completeDialog).getByRole("button", {
        name: RU.patientDetail.completePlanConfirm,
      }),
    );

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(completeRequests).toHaveLength(1);
    expect(completeRequests[0]?.headers.get("X-CSRF-Token")).toBe(CSRF_TOKEN);
    expect(
      await screen.findByText(RU.patientDetail.planCompletedBadge),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: RU.patientDetail.pausePlan }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: RU.patientDetail.completePlan }),
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.messagePatient }),
    );
    await waitFor(() => {
      expect(createConsRequests).toHaveLength(1);
    });
    expect(createConsRequests[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );
    expect(
      await screen.findByRole("heading", { name: RU.routes.consultations.title }),
    ).toBeInTheDocument();
  });

  it("strips trailing colons in expanded check-in answers and formats Russian pain units without nested parens", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = getUrl(asRequest(input));
      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse({
          ...MOCK_PATIENT_DETAIL,
          recent_checkins: [
            {
              id: "chk-colon",
              checkin_def_id: "chk-def-1",
              checkin_title: "Ежедневный опрос",
              submitted_at: "2026-12-10T09:00:00Z",
              answer_count: 1,
              answers: [
                {
                  question_id: "body_temp",
                  question_text: "Укажите температуру тела (°C), например 36.6:",
                  answer_label: "36.7",
                },
              ],
            },
          ],
        });
      }
      if (url.pathname === "/api/v1/patients/pat-1/metrics") {
        return jsonResponse({
          definitions: [
            {
              id: "md-pain",
              key: "pain_0_10",
              title: "Уровень боли",
              unit: "баллы (0-10)",
              min_value: 0,
              max_value: 10,
            },
          ],
          entries: [],
        });
      }
      if (url.pathname === "/api/v1/patients/pat-1/triage") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1");

    expect(
      await screen.findByText("Диапазон ввода: 0–10 баллов"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("option", { name: "Уровень боли (баллы)" }),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.patientDetail.checkinShowAnswers }),
    );
    expect(
      screen.getByText("Укажите температуру тела (°C), например 36.6:"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/::/)).not.toBeInTheDocument();

    expect(formatMetricOptionLabel("Уровень боли", "баллы (0-10)")).toBe(
      "Уровень боли (баллы)",
    );
    expect(formatMetricRange(0, 10, "баллы (0-10)")).toBe("0–10 баллов");
    expect(formatMetricValueWithUnit(1, "баллы")).toBe("1 балл");
    expect(formatMetricValueWithUnit(4, "баллы")).toBe("4 балла");
    expect(formatMetricValueWithUnit(8, "баллы (0-10)")).toBe("8 баллов");
    expect(formatMetricValueWithUnit(4.5, "баллы")).toBe("4.5 балла");
  });

  it("allows invite reissue for withdrawn non-deleted patients and hides it for deleted patients", async () => {
    let patientState: PatientSummary = {
      ...PATIENT_1,
      display_name: "Ларина Е.П. (№104)",
      status: "withdrawn",
      telegram_connected: false,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);
      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1" && request.method === "GET") {
        return jsonResponse({
          ...MOCK_PATIENT_DETAIL,
          patient: patientState,
        });
      }
      if (url.pathname === "/api/v1/patients/pat-1/metrics") {
        return jsonResponse({ definitions: [], entries: [] });
      }
      if (url.pathname === "/api/v1/patients/pat-1/triage") {
        return jsonResponse({ items: [], next_cursor: null });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/invites" &&
        request.method === "POST"
      ) {
        patientState = { ...patientState, status: "invited" };
        return jsonResponse(
          {
            invite_url: "https://t.me/adherence_demo_bot?start=inv_reconnect",
            expires_at: "2026-12-15T10:00:00Z",
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    const { unmount } = renderApp("/patients/pat-1");

    expect(
      await screen.findByRole("heading", { name: "Ларина Е.П. (№104)" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: RU.patientDetail.messagePatient }),
    ).not.toBeInTheDocument();

    const reissueBtn = screen.getByRole("button", {
      name: RU.patientDetail.reissueInvite,
    });
    await user.click(reissueBtn);
    const dialog = await screen.findByRole("dialog");
    expect(
      within(dialog).getByLabelText(RU.patientDetail.inviteUrlLabel),
    ).toHaveValue("https://t.me/adherence_demo_bot?start=inv_reconnect");
    unmount();

    patientState = {
      ...PATIENT_1,
      display_name: "Удалённый пациент",
      status: "withdrawn",
      telegram_connected: false,
    };
    renderApp("/patients/pat-1");
    expect(
      await screen.findByRole("heading", { name: "Удалённый пациент" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: RU.patientDetail.reissueInvite }),
    ).not.toBeInTheDocument();
  });
});
