import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { PlanVersionDetail } from "../hooks/usePatients";
import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { RU } from "../i18n/ru";
import {
  draftToCreatePlanVersionRequest,
  planVersionToDraft,
  validatePlanDraft,
} from "../lib/planMapper";
import { buildRuleDescriptions } from "../lib/planRuleSummary";
import {
  CSRF_TOKEN,
  MOCK_ME_LLM_ON,
  MOCK_OVERVIEW,
  MOCK_PATIENT_DETAIL,
  MOCK_PLAN_VERSION_1,
  MOCK_PROTOCOL_DETAIL,
  PROTOCOLS,
  asRequest,
  collectObjectKeys,
  expectNoForbiddenUiJargon,
  getUrl,
  jsonResponse,
  renderApp,
} from "./fixtures/planFixtures";

describe("PlanEditorPage and planMapper", () => {
  it("enforces mandatory change_note, strips id keys, maps rule_code/condition to code/when, preserves checkins, and renders version history", async () => {
    const versionPosts: Array<{ request: Request; body: unknown }> = [];
    const versionsList: PlanVersionDetail[] = [MOCK_PLAN_VERSION_1];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse(MOCK_PATIENT_DETAIL);
      }
      if (url.pathname === "/api/v1/protocols") {
        return jsonResponse({ items: PROTOCOLS });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "GET"
      ) {
        return jsonResponse({ items: versionsList });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "POST"
      ) {
        const parsed: unknown = await request.clone().json();
        versionPosts.push({ request, body: parsed });
        versionsList.unshift({
          ...MOCK_PLAN_VERSION_1,
          id: "ver-2",
          number: 2,
          change_note: "Сдвинуто вечернее время",
          created_at: "2026-12-11T10:00:00Z",
        });
        return jsonResponse(
          {
            plan_id: "plan-1",
            plan_version_id: "ver-2",
            version_number: 2,
            cancelled_occurrences: 3,
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1/plan");

    expect(
      await screen.findByText(
        RU.common.illustrativeProtocol,
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(RU.planEditor.illustrativeBanner)).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByDisplayValue("Препарат А (утро)")).toBeInTheDocument();
    });
    expect(screen.queryByText("RF_FEVER_HIGH")).not.toBeInTheDocument();
    expect(screen.queryByText("triage.urgent.fever")).not.toBeInTheDocument();
    expect(screen.getByText("Температура тела >= 38.5 °C")).toBeInTheDocument();
    expectNoForbiddenUiJargon(document.body.textContent);

    await user.click(
      screen.getByRole("button", { name: RU.planEditor.saveButton }),
    );
    expect(
      screen.getAllByText(RU.planEditor.validationChangeNoteRequired).length,
    ).toBeGreaterThan(0);
    expect(versionPosts).toHaveLength(0);

    const changeNoteInput = screen.getByLabelText(RU.planEditor.changeNoteLabel);
    await user.type(changeNoteInput, "Сдвинуто вечернее время");
    await user.click(
      screen.getByRole("button", { name: RU.planEditor.saveButton }),
    );

    expect(
      await screen.findByText(/Создана версия v2\./),
    ).toBeInTheDocument();
    expect(versionPosts).toHaveLength(1);
    expect(versionPosts[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );

    // Проверяем строгий контракт CreatePlanVersionRequest (extra="forbid"):
    // ни одного поля "id" в items/metrics/triage_rules, code/when сохранены, checkins сохранены.
    const payload = versionPosts[0]?.body as Record<string, unknown>;
    expect(payload["change_note"]).toBe("Сдвинуто вечернее время");
    expect(collectObjectKeys(payload["items"])).not.toContain("id");
    expect(collectObjectKeys(payload["metrics"])).not.toContain("id");
    expect(collectObjectKeys(payload["triage_rules"])).not.toContain("id");
    expect(collectObjectKeys(payload["triage_rules"])).not.toContain(
      "rule_code",
    );
    expect(collectObjectKeys(payload["triage_rules"])).not.toContain(
      "condition",
    );

    const rules = payload["triage_rules"] as Array<Record<string, unknown>>;
    expect(rules).toHaveLength(1);
    expect(rules[0]?.["code"]).toBe("RF_FEVER_HIGH");
    expect(rules[0]?.["when"]).toEqual({
      source: "metric",
      key: "temp_c",
      op: ">=",
      value: 38.5,
    });

    const checkins = payload["checkins"] as Array<Record<string, unknown>>;
    expect(checkins).toHaveLength(1);
    expect(checkins[0]?.["slug"]).toBe("daily_check");
    expect("id" in (checkins[0] ?? {})).toBe(false);

    expect(payload["triage_default_level"]).toBe("ok");
    expect(payload["red_flag_keywords"]).toEqual(["кровь", "задыхаюсь"]);
    expect(payload["faq"]).toEqual([
      {
        key: "missed_dose",
        title: "Пропустил приём",
        keywords: ["пропустил", "забыл"],
        answer: "Не удваивайте дозу, свяжитесь с врачом через кнопку в меню.",
      },
    ]);
    expect(payload["educational_cards"]).toEqual([
      {
        key: "recovery_basics",
        title: "Памятка по восстановлению",
        body: "Соблюдайте щадящий режим.",
        keywords: ["режим"],
      },
    ]);

    await user.click(
      screen.getByRole("tab", { name: new RegExp(RU.planEditor.tabHistory) }),
    );
    expect(await screen.findByText("v2")).toBeInTheDocument();
    expect(screen.getByText("v1")).toBeInTheDocument();
    expect(screen.getByText("Сдвинуто вечернее время")).toBeInTheDocument();
  });

  it("bootstraps empty plan from protocol template, reloads same template to reset edits, and posts version with CSRF and zero id keys", async () => {
    const versionPosts: Array<{ request: Request; body: unknown }> = [];
    const protocolFetches: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse({
          ...MOCK_PATIENT_DETAIL,
          active_plan: null,
        });
      }
      if (url.pathname === "/api/v1/protocols") {
        return jsonResponse({ items: PROTOCOLS });
      }
      if (url.pathname === "/api/v1/protocols/tpl-1") {
        protocolFetches.push(url.pathname);
        return jsonResponse(MOCK_PROTOCOL_DETAIL);
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "GET"
      ) {
        return jsonResponse({ items: [] });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "POST"
      ) {
        const parsed: unknown = await request.clone().json();
        versionPosts.push({ request, body: parsed });
        return jsonResponse(
          {
            plan_id: "plan-new",
            plan_version_id: "ver-1",
            version_number: 1,
            cancelled_occurrences: 0,
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1/plan");

    const templateSelect = await screen.findByLabelText(
      RU.planEditor.templateSelectLabel,
    );
    await waitFor(() => {
      expect(within(templateSelect).getAllByRole("option")).toHaveLength(4);
    });

    await user.selectOptions(templateSelect, "tpl-1");
    await user.click(
      screen.getByRole("button", { name: RU.planEditor.loadTemplateButton }),
    );

    const itemTitleInput = await screen.findByDisplayValue(
      "Шаблонный препарат (утро)",
    );
    expect(screen.getByDisplayValue("Температура тела")).toBeInTheDocument();
    expect(screen.queryByText("RF_TEMPLATE_FEVER")).not.toBeInTheDocument();
    expect(screen.getByText("Температура тела >= 38.5 °C")).toBeInTheDocument();
    expect(protocolFetches).toContain("/api/v1/protocols/tpl-1");

    // Редактируем название пункта, затем повторно жмём "Загрузить шаблон" для того же шаблона: правка сбрасывается.
    await user.clear(itemTitleInput);
    await user.type(itemTitleInput, "Временная правка врача");
    expect(
      screen.getByDisplayValue("Временная правка врача"),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.planEditor.loadTemplateButton }),
    );
    expect(
      await screen.findByDisplayValue("Шаблонный препарат (утро)"),
    ).toBeInTheDocument();

    await user.type(
      screen.getByLabelText(RU.planEditor.changeNoteLabel),
      "Стартовая версия по шаблону протокола",
    );
    await user.click(
      screen.getByRole("button", { name: RU.planEditor.saveButton }),
    );

    expect(
      await screen.findByText(/Создана версия v1\./),
    ).toBeInTheDocument();
    expect(versionPosts).toHaveLength(1);
    expect(versionPosts[0]?.request.headers.get("X-CSRF-Token")).toBe(
      CSRF_TOKEN,
    );

    const payload = versionPosts[0]?.body as Record<string, unknown>;
    expect(payload["template_id"]).toBe("tpl-1");
    expect(payload["change_note"]).toBe("Стартовая версия по шаблону протокола");
    expect(collectObjectKeys(payload["items"])).not.toContain("id");
    expect(collectObjectKeys(payload["metrics"])).not.toContain("id");
    expect(collectObjectKeys(payload["triage_rules"])).not.toContain("id");

    const checkins = payload["checkins"] as Array<Record<string, unknown>>;
    expect(checkins).toHaveLength(1);
    expect(checkins[0]?.["slug"]).toBe("post_op_daily");
    expect("id" in (checkins[0] ?? {})).toBe(false);
  });

  it("supports PlanCheckinsSection: hides schedule UI with manualRunHint, triage_rules protection, adding text question, filtering disabled surveys, and schedule round-trip", async () => {
    const versionPosts: Array<{ request: Request; body: unknown }> = [];

    const checkinsProtectedVersion: PlanVersionDetail = {
      ...MOCK_PLAN_VERSION_1,
      checkins: [
        {
          id: "chk-morning",
          slug: "morning_survey",
          title: "Утренний опрос",
          schedule: {
            times: ["09:00"],
            days_of_week: [1, 2, 3, 4, 5, 6, 7],
          },
          questions: [
            {
              id: "wound_state",
              text: "Состояние шва",
              type: "choice",
              required: true,
              options: [
                { value: "bleeding", label: "Кровоточивость" },
                { value: "clean", label: "Сухо и чисто" },
                { value: "redness", label: "Покраснение" },
              ],
            },
            {
              id: "sleep_ok",
              text: "Хорошо ли вы спали?",
              type: "bool",
              required: false,
            },
          ],
        },
        {
          id: "chk-evening",
          slug: "evening_survey",
          title: "Вечерний опрос",
          schedule: {
            times: ["20:00"],
            days_of_week: [1, 2, 3, 4, 5, 6, 7],
          },
          questions: [
            {
              id: "evening_feel",
              text: "Как прошёл день?",
              type: "bool",
              required: true,
            },
          ],
        },
      ],
      triage_rules: [
        ...MOCK_PLAN_VERSION_1.triage_rules,
        {
          id: "rule-wound-bleed",
          rule_code: "RF_WOUND_BLEED",
          level: "urgent",
          priority: 1,
          is_red_flag: true,
          message_key: "triage.urgent.bleed",
          condition: {
            source: "answer",
            key: "wound_state",
            op: "in",
            value: ["bleeding"],
          },
        },
      ],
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
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse(MOCK_PATIENT_DETAIL);
      }
      if (url.pathname === "/api/v1/protocols") {
        return jsonResponse({ items: PROTOCOLS });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "GET"
      ) {
        return jsonResponse({ items: [checkinsProtectedVersion] });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "POST"
      ) {
        const parsed: unknown = await request.clone().json();
        versionPosts.push({ request, body: parsed });
        return jsonResponse(
          {
            plan_id: "plan-1",
            plan_version_id: "ver-2",
            version_number: 2,
            cancelled_occurrences: 0,
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1/plan");

    expect(
      await screen.findByDisplayValue("Утренний опрос"),
    ).toBeInTheDocument();

    // Поля расписания/дней недели для опросов скрыты, отображается подсказка о ручном запуске.
    expect(
      screen.getAllByText(PLAN_EDITOR_RU.checkins.manualRunHint).length,
    ).toBeGreaterThan(0);
    expect(
      screen.queryByLabelText("Время отправки (ЧЧ:ММ через запятую)"),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Дни недели")).not.toBeNull(); // Только у пунктов плана (1 раз)

    const switches = screen.getAllByRole("switch");
    expect(switches).toHaveLength(2);
    // Опрос 1 защищён правилами оценки, поэтому его нельзя выключить.
    expect(switches[0]).toBeDisabled();
    expect(switches[1]).not.toBeDisabled();

    // Вопрос #1 ("Состояние шва") защищён: смена типа и удаление заблокированы, защищённый вариант ответа нельзя удалить.
    const woundInput = screen.getByDisplayValue("Состояние шва");
    const woundContainer = woundInput.closest("div.space-y-3");
    expect(woundContainer).not.toBeNull();
    if (woundContainer) {
      expect(
        within(woundContainer as HTMLElement).getByLabelText(
          PLAN_EDITOR_RU.checkins.fieldQuestionType,
        ),
      ).toBeDisabled();
      expect(
        within(woundContainer as HTMLElement).getByText(
          PLAN_EDITOR_RU.checkins.optionReferencedBadge,
        ),
      ).toBeInTheDocument();

      // Редактируем подпись защищённого варианта ответа: value "bleeding" должен сохраниться.
      const bleedInput = within(woundContainer as HTMLElement).getByDisplayValue(
        "Кровоточивость",
      );
      await user.clear(bleedInput);
      await user.type(bleedInput, "Сильная кровоточивость");

      // Проверяем, что удаление защищённой опции заблокировано, а незащищённой доступно.
      const optionDeleteButtons = within(woundContainer as HTMLElement)
        .getAllByRole("button", { name: RU.planEditor.removeItem })
        .slice(1);
      expect(optionDeleteButtons[0]).toBeDisabled();
      expect(optionDeleteButtons[1]).not.toBeDisabled();
      await user.click(optionDeleteButtons[1] as HTMLElement);
      expect(
        within(woundContainer as HTMLElement).queryByDisplayValue(
          "Сухо и чисто",
        ),
      ).not.toBeInTheDocument();
    }

    const sleepInput = screen.getByDisplayValue("Хорошо ли вы спали?");
    const sleepContainer = sleepInput.closest("div.space-y-3");
    expect(sleepContainer).not.toBeNull();
    if (sleepContainer) {
      await user.click(
        within(sleepContainer as HTMLElement).getByRole("button", {
          name: RU.planEditor.removeItem,
        }),
      );
    }
    expect(
      screen.queryByDisplayValue("Хорошо ли вы спали?"),
    ).not.toBeInTheDocument();

    const addQuestionButtons = screen.getAllByRole("button", {
      name: PLAN_EDITOR_RU.checkins.addQuestionButton,
    });
    await user.click(addQuestionButtons[0] as HTMLElement);

    const questionTextInputs = screen.getAllByLabelText(
      PLAN_EDITOR_RU.checkins.fieldQuestionText,
    );
    const newQuestionInput = questionTextInputs[1];
    expect(newQuestionInput).toBeDefined();
    if (newQuestionInput) {
      await user.type(newQuestionInput, "Жалобы сегодня");
      const newQuestionBox = newQuestionInput.closest("div.space-y-3");
      if (newQuestionBox) {
        const typeSelect = within(newQuestionBox as HTMLElement).getByLabelText(
          PLAN_EDITOR_RU.checkins.fieldQuestionType,
        );
        await user.selectOptions(typeSelect, "text");
        expect(
          within(newQuestionBox as HTMLElement).queryByLabelText(
            PLAN_EDITOR_RU.checkins.fieldMin,
          ),
        ).not.toBeInTheDocument();
      }
    }

    await user.click(switches[1] as HTMLElement);
    expect(
      screen.getByText(PLAN_EDITOR_RU.checkins.disabledNotice),
    ).toBeInTheDocument();

    // Добавляем новый опрос без видимых полей расписания: сохраняется с дефолтным schedule.times=["20:00"].
    await user.click(
      screen.getByRole("button", { name: PLAN_EDITOR_RU.checkins.addButton }),
    );
    const surveyTitleInputs = screen.getAllByLabelText(
      PLAN_EDITOR_RU.checkins.fieldTitle,
    );
    const newSurveyTitle = surveyTitleInputs[surveyTitleInputs.length - 1];
    expect(newSurveyTitle).toBeDefined();
    if (newSurveyTitle) {
      await user.type(newSurveyTitle, "Дневной контроль");
      const newSurveyCard = newSurveyTitle.closest("div.space-y-4");
      expect(newSurveyCard).not.toBeNull();
      if (newSurveyCard) {
        const newSurveyQuestionInput = within(
          newSurveyCard as HTMLElement,
        ).getByLabelText(PLAN_EDITOR_RU.checkins.fieldQuestionText);
        await user.type(newSurveyQuestionInput, "Есть ли жалобы?");
      }
    }

    await user.type(
      screen.getByLabelText(RU.planEditor.changeNoteLabel),
      "Обновлены опросы и добавлен текстовый вопрос",
    );
    await user.click(
      screen.getByRole("button", { name: RU.planEditor.saveButton }),
    );

    expect(
      await screen.findByText(/Создана версия v2\./),
    ).toBeInTheDocument();
    expect(versionPosts).toHaveLength(1);
    const payload = versionPosts[0]?.body as Record<string, unknown>;
    const savedCheckins = payload["checkins"] as Array<Record<string, unknown>>;
    // Отключённый "Вечерний опрос" не попадает в payload, существующий schedule сохраняется, новый опрос получает ["20:00"].
    expect(savedCheckins).toHaveLength(2);
    expect(savedCheckins[0]?.["slug"]).toBe("morning_survey");
    expect(savedCheckins[0]?.["schedule"]).toEqual({
      times: ["09:00"],
      interval_hours: null,
      anchor_time: null,
      days_of_week: [1, 2, 3, 4, 5, 6, 7],
      duration_days: null,
      start_on: null,
      end_on: null,
    });
    expect(savedCheckins[1]?.["slug"]).toBe("dnevnoy_kontrol");
    expect(savedCheckins[1]?.["schedule"]).toEqual({
      times: ["20:00"],
      interval_hours: null,
      anchor_time: null,
      days_of_week: [1, 2, 3, 4, 5, 6, 7],
      duration_days: null,
      start_on: null,
      end_on: null,
    });

    const savedQuestions = savedCheckins[0]?.["questions"] as Array<
      Record<string, unknown>
    >;
    expect(savedQuestions).toHaveLength(2);
    expect(savedQuestions[0]?.["id"]).toBe("wound_state");
    const savedOptions = savedQuestions[0]?.["options"] as Array<
      Record<string, unknown>
    >;
    expect(savedOptions[0]).toEqual({
      value: "bleeding",
      label: "Сильная кровоточивость",
    });
    expect(savedQuestions[1]).toMatchObject({
      type: "text",
      text: "Жалобы сегодня",
      min: null,
      max: null,
      options: null,
    });
    expect(typeof savedQuestions[1]?.["id"]).toBe("string");
    expect((savedQuestions[1]?.["id"] as string).length).toBeGreaterThan(0);
  });

  it("supports schedule presets, Дублировать, Дополнительные настройки collapse/auto-open, auto-slug metrics/FAQs, red flags and cards", async () => {
    const versionPosts: Array<{ request: Request; body: unknown }> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse(MOCK_PATIENT_DETAIL);
      }
      if (url.pathname === "/api/v1/protocols") {
        return jsonResponse({ items: PROTOCOLS });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "GET"
      ) {
        return jsonResponse({ items: [MOCK_PLAN_VERSION_1] });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "POST"
      ) {
        const parsed: unknown = await request.clone().json();
        versionPosts.push({ request, body: parsed });
        return jsonResponse(
          {
            plan_id: "plan-1",
            plan_version_id: "ver-2",
            version_number: 2,
            cancelled_occurrences: 2,
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1/plan");

    expect(
      await screen.findByDisplayValue("Препарат А (утро)"),
    ).toBeInTheDocument();

    // "Дополнительные настройки" по умолчанию свёрнуты и раскрываются по клику.
    const advButton = screen.getByRole("button", {
      name: PLAN_EDITOR_RU.items.advancedToggle,
    });
    expect(advButton).toHaveAttribute("aria-expanded", "false");
    expect(
      screen.queryByLabelText(RU.planEditor.fieldRepeatCount),
    ).not.toBeInTheDocument();

    await user.click(advButton);
    expect(advButton).toHaveAttribute("aria-expanded", "true");
    const repeatCountInput = screen.getByLabelText(
      RU.planEditor.fieldRepeatCount,
    );

    // Вводим невалидное значение, сворачиваем блок и пытаемся сохранить: блок автоматически раскрывается с ошибкой.
    await user.clear(repeatCountInput);
    await user.type(repeatCountInput, "9");
    await user.click(advButton);
    expect(
      screen.queryByLabelText(RU.planEditor.fieldRepeatCount),
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: RU.planEditor.saveButton }),
    );
    expect(
      await screen.findByLabelText(RU.planEditor.fieldRepeatCount),
    ).toBeInTheDocument();
    expect(
      screen.getAllByText(RU.planEditor.validationRepeatCount).length,
    ).toBeGreaterThan(0);

    await user.clear(screen.getByLabelText(RU.planEditor.fieldRepeatCount));
    await user.type(screen.getByLabelText(RU.planEditor.fieldRepeatCount), "2");

    // Готовые варианты расписания, "Время начала (ЧЧ:ММ)" в интервальном режиме и кнопка "Дублировать".
    await user.click(
      screen.getByRole("button", {
        name: PLAN_EDITOR_RU.items.presetEvery12Hours,
      }),
    );
    expect(RU.planEditor.fieldAnchorTime).toBe("Время начала (ЧЧ:ММ)");
    expect(
      screen.getByLabelText(RU.planEditor.fieldAnchorTime),
    ).toHaveValue("08:00");

    await user.click(
      screen.getByRole("button", {
        name: PLAN_EDITOR_RU.items.presetThreeTimes,
      }),
    );
    expect(
      screen.getByLabelText(RU.planEditor.fieldTimes),
    ).toHaveValue("08:00, 14:00, 20:00");

    await user.click(
      screen.getByRole("button", {
        name: PLAN_EDITOR_RU.items.duplicateButton,
      }),
    );
    expect(
      screen.getByDisplayValue(`Препарат А (утро) ${PLAN_EDITOR_RU.items.copySuffix}`),
    ).toBeInTheDocument();

    // Добавляем показатель, FAQ, дополнительный тревожный симптом и карточку (ключи генерируются автоматически).
    await user.click(
      screen.getByRole("button", { name: RU.planEditor.addMetric }),
    );
    const metricTitleInputs = screen.getAllByLabelText(
      RU.planEditor.fieldMetricTitle,
    );
    const newMetricInput = metricTitleInputs[metricTitleInputs.length - 1];
    expect(newMetricInput).toBeDefined();
    if (newMetricInput) {
      await user.type(newMetricInput, "Пульс");
      const metricBox = newMetricInput.closest("div.space-y-3");
      if (metricBox) {
        await user.type(
          within(metricBox as HTMLElement).getByLabelText(
            RU.planEditor.fieldMetricUnit,
          ),
          "уд/мин",
        );
        await user.type(
          within(metricBox as HTMLElement).getByLabelText(
            RU.planEditor.fieldMetricMin,
          ),
          "55",
        );
        await user.type(
          within(metricBox as HTMLElement).getByLabelText(
            RU.planEditor.fieldMetricMax,
          ),
          "95",
        );
      }
    }

    const faqSectionCard = screen
      .getByText(RU.planEditor.faqTitle)
      .closest("div")?.parentElement?.parentElement;
    expect(faqSectionCard).not.toBeNull();
    if (faqSectionCard) {
      await user.click(
        within(faqSectionCard).getByRole("button", {
          name: RU.planEditor.addFaq,
        }),
      );
    }
    const faqTitleInputs = screen.getAllByLabelText(RU.planEditor.fieldFaqTitle);
    const newFaqInput = faqTitleInputs[faqTitleInputs.length - 1];
    expect(newFaqInput).toBeDefined();
    if (newFaqInput) {
      await user.type(newFaqInput, "Приём с пищей");
      const faqBox = newFaqInput.closest("div.space-y-3");
      if (faqBox) {
        await user.type(
          within(faqBox as HTMLElement).getByLabelText(
            RU.planEditor.fieldFaqKeywords,
          ),
          "еда",
        );
        await user.type(
          within(faqBox as HTMLElement).getByLabelText(
            RU.planEditor.fieldFaqAnswer,
          ),
          "После еды.",
        );
      }
    }

    await user.click(
      screen.getByRole("button", {
        name: PLAN_EDITOR_RU.safety.addRedFlagButton,
      }),
    );
    const redFlagInputs = screen.getAllByPlaceholderText(
      PLAN_EDITOR_RU.safety.redFlagPlaceholder,
    );
    const newRedFlagInput = redFlagInputs[redFlagInputs.length - 1];
    expect(newRedFlagInput).toBeDefined();
    if (newRedFlagInput) {
      await user.type(newRedFlagInput, "потеря сознания");
    }

    await user.click(
      screen.getByRole("button", { name: PLAN_EDITOR_RU.safety.addCardButton }),
    );
    const cardTitleInputs = screen.getAllByLabelText(
      PLAN_EDITOR_RU.safety.fieldCardTitle,
    );
    const newCardInput = cardTitleInputs[cardTitleInputs.length - 1];
    expect(newCardInput).toBeDefined();
    if (newCardInput) {
      await user.type(newCardInput, "Питьевой режим");
      const cardBox = newCardInput.closest("div.space-y-3");
      if (cardBox) {
        await user.type(
          within(cardBox as HTMLElement).getByLabelText(
            PLAN_EDITOR_RU.safety.fieldCardKeywords,
          ),
          "вода",
        );
        await user.type(
          within(cardBox as HTMLElement).getByLabelText(
            PLAN_EDITOR_RU.safety.fieldCardBody,
          ),
          "Пейте воду.",
        );
      }
    }

    await user.type(
      screen.getByLabelText(RU.planEditor.changeNoteLabel),
      "Правки плана",
    );
    await user.click(
      screen.getByRole("button", { name: RU.planEditor.saveButton }),
    );

    expect(
      await screen.findByText(/Создана версия v2\./),
    ).toBeInTheDocument();
    expect(versionPosts).toHaveLength(1);
    const payload = versionPosts[0]?.body as Record<string, unknown>;
    expect(payload["red_flag_keywords"]).toEqual([
      "кровь",
      "задыхаюсь",
      "потеря сознания",
    ]);
    const savedMetrics = payload["metrics"] as Array<Record<string, unknown>>;
    expect(savedMetrics[1]?.["key"]).toBe("puls");
    const savedFaq = payload["faq"] as Array<Record<string, unknown>>;
    expect(savedFaq[1]?.["key"]).toBe("priyom_s_pishchey");
    const savedCards = payload["educational_cards"] as Array<
      Record<string, unknown>
    >;
    expect(savedCards[1]?.["key"]).toBe("pitevoy_rezhim");
    expectNoForbiddenUiJargon(document.body.textContent);
  }, 15000);

  it("supports template replacement confirmation dialog on existing plan and planMapper check-in schedule round-trip bounds", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse(MOCK_PATIENT_DETAIL);
      }
      if (url.pathname === "/api/v1/protocols") {
        return jsonResponse({ items: PROTOCOLS });
      }
      if (url.pathname === "/api/v1/protocols/tpl-1") {
        return jsonResponse(MOCK_PROTOCOL_DETAIL);
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "GET"
      ) {
        return jsonResponse({ items: [MOCK_PLAN_VERSION_1] });
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1/plan");

    expect(
      await screen.findByDisplayValue("Препарат А (утро)"),
    ).toBeInTheDocument();

    await user.selectOptions(
      screen.getByLabelText(RU.planEditor.templateSelectLabel),
      "tpl-1",
    );
    await user.click(
      screen.getByRole("button", {
        name: PLAN_EDITOR_RU.template.replaceButton,
      }),
    );
    const confirmDialog = await screen.findByRole("dialog");
    expect(
      within(confirmDialog).getByText(PLAN_EDITOR_RU.template.confirmTitle),
    ).toBeInTheDocument();

    await user.click(
      within(confirmDialog).getByRole("button", { name: RU.common.cancel }),
    );
    expect(
      screen.getByDisplayValue("Препарат А (утро)"),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", {
        name: PLAN_EDITOR_RU.template.replaceButton,
      }),
    );
    const secondDialog = await screen.findByRole("dialog");
    await user.click(
      within(secondDialog).getByRole("button", {
        name: PLAN_EDITOR_RU.template.confirmAction,
      }),
    );
    expect(
      await screen.findByDisplayValue("Шаблонный препарат (утро)"),
    ).toBeInTheDocument();

    // Проверка planMapper: интервал 1..24 сохраняется, вне 1..24 -> ["09:00"], пустые times -> ["20:00"].
    const intervalVersion: PlanVersionDetail = {
      ...MOCK_PLAN_VERSION_1,
      checkins: [
        {
          id: "chk-interval",
          slug: "interval_check",
          title: "Интервальный опрос",
          schedule: {
            times: [],
            interval_hours: 12,
            anchor_time: "08:00",
            days_of_week: [1, 3, 5],
          },
          questions: [
            { id: "q_ok", text: "Самочувствие в норме?", type: "bool", required: true },
          ],
        },
        {
          id: "chk-bad-interval",
          slug: "bad_interval_check",
          title: "Некорректный интервал",
          schedule: {
            times: [],
            interval_hours: 48,
            anchor_time: "08:00",
            days_of_week: [1, 2, 3, 4, 5, 6, 7],
          },
          questions: [
            { id: "q_ok2", text: "Есть жалобы?", type: "bool", required: true },
          ],
        },
      ],
    };
    const draft = planVersionToDraft(intervalVersion, null);
    draft.changeNote = "Проверка round-trip";
    expect(draft.checkins[1]?.scheduleIntervalHours).toBeNull();
    expect(draft.checkins[1]?.scheduleTimes).toBe("09:00");
    if (draft.checkins[0]) {
      draft.checkins[0].scheduleTimes = "";
    }
    expect(validatePlanDraft(draft).isValid).toBe(true);
    const req = draftToCreatePlanVersionRequest(draft);
    expect(req.checkins?.[0]?.schedule).toMatchObject({
      times: [],
      interval_hours: 12,
      anchor_time: "08:00",
      days_of_week: [1, 3, 5],
    });
    expect(req.checkins?.[1]?.schedule).toMatchObject({
      times: ["09:00"],
      interval_hours: null,
      anchor_time: null,
    });
    if (draft.checkins[1]) {
      draft.checkins[1].scheduleTimes = "";
      draft.checkins[1].scheduleIntervalHours = null;
    }
    const reqFallback = draftToCreatePlanVersionRequest(draft);
    expect(reqFallback.checkins?.[1]?.schedule.times).toEqual(["20:00"]);
  });

  it("deduplicates paired answer/metric clauses and inflects Russian pain units in buildRuleDescriptions", () => {
    const descriptions = buildRuleDescriptions(
      [
        {
          localId: "c1",
          slug: "daily_post_op",
          title: "Ежедневный опрос",
          enabled: true,
          scheduleTimes: "19:00",
          scheduleIntervalHours: null,
          scheduleAnchorTime: null,
          scheduleDays: [1, 2, 3, 4, 5, 6, 7],
          scheduleDurationDays: null,
          scheduleStartOn: null,
          scheduleEndOn: null,
          questions: [
            {
              localId: "q1",
              id: "body_temp",
              text: "Укажите температуру тела (°C), например 36.6:",
              type: "number",
              required: true,
              min: "34",
              max: "42.5",
              options: [],
            },
            {
              localId: "q2",
              id: "pain_0_10",
              text: "Оцените уровень боли от 0 (нет боли) до 10 (нестерпимая боль):",
              type: "scale",
              required: true,
              min: "0",
              max: "10",
              options: [],
            },
          ],
        },
      ],
      [
        {
          localId: "m1",
          key: "body_temp",
          title: "Температура тела",
          unit: "°C",
          minValue: "34",
          maxValue: "42.5",
          timesText: "08:00",
          scheduleIntervalHours: null,
          scheduleAnchorTime: null,
          scheduleDaysOfWeek: [1, 2, 3, 4, 5, 6, 7],
          scheduleDurationDays: null,
          scheduleStartOn: null,
          scheduleEndOn: null,
        },
        {
          localId: "m2",
          key: "pain_0_10",
          title: "Уровень боли",
          unit: "баллы",
          minValue: "0",
          maxValue: "10",
          timesText: "",
          scheduleIntervalHours: null,
          scheduleAnchorTime: null,
          scheduleDaysOfWeek: [1, 2, 3, 4, 5, 6, 7],
          scheduleDurationDays: null,
          scheduleStartOn: null,
          scheduleEndOn: null,
        },
      ],
      [
        {
          when: {
            any: [
              { source: "answer", key: "body_temp", op: ">=", value: 38.5 },
              { source: "metric", key: "body_temp", op: ">=", value: 38.5 },
            ],
          },
        },
        {
          when: {
            any: [
              {
                all: [
                  { source: "answer", key: "pain_0_10", op: ">=", value: 4 },
                  { source: "answer", key: "pain_0_10", op: "<", value: 6 },
                ],
              },
              {
                all: [
                  { source: "metric", key: "pain_0_10", op: ">=", value: 4 },
                  { source: "metric", key: "pain_0_10", op: "<", value: 6 },
                ],
              },
            ],
          },
        },
      ],
    );

    expect(descriptions).toEqual([
      "Температура тела >= 38.5 °C",
      "Уровень боли >= 4 балла И Уровень боли < 6 баллов",
    ]);
  });

  it("generates globally unique question IDs across checkins and guards unsaved edits with beforeunload", async () => {
    const versionPosts: Array<{ request: Request; body: unknown }> = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const request = asRequest(input);
      const url = getUrl(request);

      if (url.pathname === "/api/v1/auth/me") {
        return jsonResponse(MOCK_ME_LLM_ON);
      }
      if (url.pathname === "/api/v1/metrics/overview") {
        return jsonResponse(MOCK_OVERVIEW);
      }
      if (url.pathname === "/api/v1/patients/pat-1") {
        return jsonResponse(MOCK_PATIENT_DETAIL);
      }
      if (url.pathname === "/api/v1/protocols") {
        return jsonResponse({ items: PROTOCOLS });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "GET"
      ) {
        return jsonResponse({ items: [MOCK_PLAN_VERSION_1] });
      }
      if (
        url.pathname === "/api/v1/patients/pat-1/plan/versions" &&
        request.method === "POST"
      ) {
        const parsed: unknown = await request.clone().json();
        versionPosts.push({ request, body: parsed });
        return jsonResponse(
          {
            plan_id: "plan-1",
            plan_version_id: "ver-2",
            version_number: 2,
            cancelled_occurrences: 0,
          },
          201,
        );
      }
      return jsonResponse({}, 404);
    });

    const user = userEvent.setup();
    renderApp("/patients/pat-1/plan");

    expect(
      await screen.findByDisplayValue("Препарат А (утро)"),
    ).toBeInTheDocument();

    // До правок пользователя beforeunload не блокирует закрытие вкладки.
    const cleanUnloadEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(cleanUnloadEvent);
    expect(cleanUnloadEvent.defaultPrevented).toBe(false);

    // Добавляем второй опрос с тем же текстом вопроса, что и в первом опросе ("Есть ли жалобы?").
    await user.click(
      screen.getByRole("button", { name: PLAN_EDITOR_RU.checkins.addButton }),
    );
    const surveyTitleInputs = screen.getAllByLabelText(
      PLAN_EDITOR_RU.checkins.fieldTitle,
    );
    const secondSurveyTitle = surveyTitleInputs[surveyTitleInputs.length - 1];
    expect(secondSurveyTitle).toBeDefined();
    if (secondSurveyTitle) {
      await user.type(secondSurveyTitle, "Вечерний опрос");
      const secondCard = secondSurveyTitle.closest("div.space-y-4");
      expect(secondCard).not.toBeNull();
      if (secondCard) {
        const questionInput = within(secondCard as HTMLElement).getByLabelText(
          PLAN_EDITOR_RU.checkins.fieldQuestionText,
        );
        // Первый опрос уже содержит вопрос "Общее состояние" (id="feel_ok");
        // проверим коллизию двух новых вопросов с одинаковым текстом в разных опросах.
        await user.type(questionInput, "Качество сна");
      }
    }

    const addQuestionButtons = screen.getAllByRole("button", {
      name: PLAN_EDITOR_RU.checkins.addQuestionButton,
    });
    await user.click(addQuestionButtons[0] as HTMLElement);
    const firstSurveyCard = surveyTitleInputs[0]?.closest("div.space-y-4");
    expect(firstSurveyCard).not.toBeNull();
    if (firstSurveyCard) {
      const qInputs = within(firstSurveyCard as HTMLElement).getAllByLabelText(
        PLAN_EDITOR_RU.checkins.fieldQuestionText,
      );
      const addedQ = qInputs[qInputs.length - 1];
      expect(addedQ).toBeDefined();
      if (addedQ) {
        await user.type(addedQ, "Качество сна");
      }
    }

    // После правок черновика beforeunload предупреждает о несохранённых изменениях.
    const dirtyUnloadEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirtyUnloadEvent);
    expect(dirtyUnloadEvent.defaultPrevented).toBe(true);

    await user.type(
      screen.getByLabelText(RU.planEditor.changeNoteLabel),
      "Добавлены вопросы с одинаковым текстом в разных опросах",
    );
    await user.click(
      screen.getByRole("button", { name: RU.planEditor.saveButton }),
    );

    expect(
      await screen.findByText(/Создана версия v2\./),
    ).toBeInTheDocument();
    expect(versionPosts).toHaveLength(1);

    const payload = versionPosts[0]?.body as Record<string, unknown>;
    const savedCheckins = payload["checkins"] as Array<{
      questions: Array<{ id: string; text: string }>;
    }>;
    const allIds = savedCheckins.flatMap((c) => c.questions.map((q) => q.id));
    expect(new Set(allIds).size).toBe(allIds.length);
    expect(allIds).toContain("kachestvo_sna");
    expect(allIds).toContain("kachestvo_sna_2");

    // После успешного сохранения флаг isDirty сбрасывается.
    const savedUnloadEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(savedUnloadEvent);
    expect(savedUnloadEvent.defaultPrevented).toBe(false);
  }, 15000);
});
