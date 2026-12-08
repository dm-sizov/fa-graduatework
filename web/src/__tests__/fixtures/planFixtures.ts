import { createElement } from "react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { expect } from "vitest";

import { AuthProvider } from "../../api/auth";
import type { MeResponse, MetricsOverviewResponse } from "../../api/client";
import { AppRoutes } from "../../App";
import type {
  PatientDetailResponse,
  PatientSummary,
  PlanVersionDetail,
  ProtocolTemplateDetail,
  ProtocolTemplateSummary,
  TriageSessionDetail,
} from "../../hooks/usePatients";

export const CSRF_TOKEN = "csrf-clinical-test-token";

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

export function expectNoForbiddenUiJargon(text: string | null | undefined): void {
  const normalized = text ?? "";
  for (const pattern of FORBIDDEN_UI_JARGON) {
    expect(normalized).not.toMatch(pattern);
  }
}

export const MOCK_ME_LLM_ON: MeResponse = {
  id: "11111111-1111-4111-8111-111111111111",
  name: "Егорова Марина",
  email: "dr.egorova@clinic.example",
  telegram_bound: true,
  llm_enabled: true,
  global_llm_enabled: true,
  csrf_token: CSRF_TOKEN,
};

export const MOCK_ME_LLM_OFF: MeResponse = {
  ...MOCK_ME_LLM_ON,
  global_llm_enabled: false,
};

export const MOCK_OVERVIEW: MetricsOverviewResponse = {
  open_escalations: 2,
  open_consultations: 1,
  adherence_rate: 0.85,
  on_time_rate: 0.8,
  avg_first_response_min: 12.4,
  remote_resolution_rate: 0.75,
  delivery_within_60s_rate: 0.98,
  escalations_by_reason: {},
  daily_series: [],
};

export const PATIENT_1: PatientSummary = {
  id: "pat-1",
  pseudo_id: "pseudo-1111-2222-3333",
  display_name: "Козлов Артём (ID-01)",
  status: "active",
  timezone: "Europe/Moscow",
  quiet_hours: { start: "22:00", end: "08:00" },
  show_medication_names: true,
  telegram_connected: true,
  created_at: "2026-12-01T08:00:00Z",
  adherence_7d: 0.86,
  open_escalations: 1,
  open_consultations: 0,
};

export const PATIENT_2: PatientSummary = {
  id: "pat-2",
  pseudo_id: "pseudo-4444-5555-6666",
  display_name: "Беляева Наталья (ID-02)",
  status: "paused",
  timezone: "Asia/Yekaterinburg",
  quiet_hours: null,
  show_medication_names: true,
  telegram_connected: false,
  created_at: "2026-12-02T09:00:00Z",
  adherence_7d: null,
  open_escalations: 0,
  open_consultations: 2,
};

export const PATIENT_3: PatientSummary = {
  id: "pat-3",
  pseudo_id: "pseudo-7777-8888-9999",
  display_name: "Фролов Сергей (ID-03)",
  status: "active",
  timezone: "Europe/Moscow",
  quiet_hours: null,
  show_medication_names: true,
  telegram_connected: true,
  created_at: "2026-12-03T10:00:00Z",
  adherence_7d: 0.92,
  open_escalations: 0,
  open_consultations: 0,
};

export const PROTOCOLS: ProtocolTemplateSummary[] = [
  {
    id: "tpl-1",
    slug: "post_op_recovery",
    title: "Послеоперационное наблюдение",
    specialty: "Хирургия",
    version: "1.0",
    is_system: true,
    is_illustrative: true,
    created_at: "2026-11-01T00:00:00Z",
  },
  {
    id: "tpl-2",
    slug: "hypertension_chronic",
    title: "Контроль артериальной гипертензии",
    specialty: "Терапия",
    version: "1.0",
    is_system: true,
    is_illustrative: true,
    created_at: "2026-11-01T00:00:00Z",
  },
  {
    id: "tpl-3",
    slug: "antibiotic_course",
    title: "Курс антибактериальной терапии",
    specialty: "Терапия",
    version: "1.0",
    is_system: true,
    is_illustrative: true,
    created_at: "2026-11-01T00:00:00Z",
  },
];

export const TRIAGE_URGENT: TriageSessionDetail = {
  id: "triage-1",
  patient_id: "pat-1",
  plan_version_id: "ver-1",
  trigger: "checkin",
  level: "urgent",
  rule_ids: ["RF_FEVER_HIGH", "RF_WOUND_BLEED"],
  reason: "Высокая температура и усиление боли в области шва",
  message_key: "triage.urgent.post_op",
  inputs: { temp_c: 39.1 },
  created_at: "2026-12-10T11:30:00Z",
};

export const MOCK_PATIENT_DETAIL: PatientDetailResponse = {
  patient: PATIENT_1,
  active_plan: {
    id: "plan-1",
    status: "active",
    current_version_id: "ver-1",
    current_version_number: 1,
    template_id: "tpl-1",
    created_at: "2026-12-01T08:05:00Z",
    updated_at: "2026-12-01T08:05:00Z",
  },
  adherence_summary: {
    period_days: 7,
    taken: 12,
    missed: 2,
    skipped: 1,
    adherence_rate: 0.8,
  },
  open_escalations: [
    {
      id: "esc-open-1",
      patient_id: "pat-1",
      patient_display_name: PATIENT_1.display_name,
      level: "urgent",
      reason: "red_flag",
      status: "open",
      context: { rule: "RF_FEVER_HIGH" },
      created_at: "2026-12-10T11:31:00Z",
    },
  ],
  recent_checkins: [
    {
      id: "chk-1",
      checkin_def_id: "chk-def-1",
      checkin_title: "Ежедневный опрос",
      submitted_at: "2026-12-10T09:00:00Z",
      answer_count: 2,
      answers: [
        {
          question_id: "pain_level",
          question_text: "Оцените уровень боли (0–10)",
          answer_label: "3",
        },
        {
          question_id: "fever_bool",
          question_text: "Есть ли температура?",
          answer_label: "Нет",
        },
      ],
    },
  ],
  dose_log: [
    {
      id: "dose-1",
      plan_item_title: "Препарат А (утро)",
      due_at: "2026-12-10T08:00:00Z",
      status: "taken",
      snooze_count: 0,
      closed_at: "2026-12-10T08:10:00Z",
      skip_reason: null,
    },
    {
      id: "dose-2",
      plan_item_title: "Препарат А (вечер)",
      due_at: "2026-12-09T20:00:00Z",
      status: "skipped",
      snooze_count: 0,
      closed_at: "2026-12-09T20:05:00Z",
      skip_reason: "side_effect",
    },
    {
      id: "dose-3",
      plan_item_title: "Препарат Б",
      due_at: "2026-12-09T12:00:00Z",
      status: "snoozed",
      snooze_count: 2,
      closed_at: null,
      skip_reason: null,
    },
    {
      id: "dose-4",
      plan_item_title: "Препарат А (утро)",
      due_at: "2026-12-08T08:00:00Z",
      status: "missed",
      snooze_count: 0,
      closed_at: "2026-12-08T09:30:00Z",
      skip_reason: null,
    },
  ],
  recent_metrics: [
    {
      id: "me-1",
      metric_key: "temp_c",
      metric_def_id: "md-1",
      value: 36.8,
      measured_at: "2026-12-09T08:00:00Z",
      source: "telegram",
    },
    {
      id: "me-2",
      metric_key: "temp_c",
      metric_def_id: "md-1",
      value: 37.4,
      measured_at: "2026-12-10T08:00:00Z",
      source: "telegram",
    },
  ],
  recent_triage: [TRIAGE_URGENT],
};

export const MOCK_PLAN_VERSION_1: PlanVersionDetail = {
  id: "ver-1",
  plan_id: "plan-1",
  number: 1,
  author_doctor_id: MOCK_ME_LLM_ON.id,
  change_note: "Стартовая версия плана",
  created_at: "2026-12-01T08:05:00Z",
  triage_default_level: "ok",
  red_flag_keywords: ["кровь", "задыхаюсь"],
  items: [
    {
      id: "item-db-1",
      kind: "medication",
      title: "Препарат А (утро)",
      instructions: "Принять после завтрака, запивая водой",
      window_minutes: 90,
      schedule: {
        times: ["08:00", "20:00"],
        days_of_week: [1, 2, 3, 4, 5, 6, 7],
      },
      remind_policy: {
        repeat_count: 2,
        repeat_every_min: 20,
        max_snoozes: 2,
        snooze_minutes: 15,
      },
      escalation_policy: {
        consecutive_misses: 3,
        rate_threshold: 0.7,
        rate_window_days: 7,
      },
    },
  ],
  metrics: [
    {
      id: "metric-db-1",
      key: "temp_c",
      title: "Температура тела",
      unit: "°C",
      min_value: 35.5,
      max_value: 37.5,
      schedule: {
        times: ["09:00"],
        days_of_week: [1, 2, 3, 4, 5, 6, 7],
      },
    },
  ],
  checkins: [
    {
      id: "checkin-db-1",
      slug: "daily_check",
      title: "Ежедневный опрос",
      schedule: {
        times: ["19:00"],
        days_of_week: [1, 2, 3, 4, 5, 6, 7],
      },
      questions: [
        {
          id: "pain_level",
          text: "Оцените уровень боли (0–10)",
          type: "scale",
          min: 0,
          max: 10,
          required: true,
        },
      ],
    },
  ],
  triage_rules: [
    {
      id: "rule-db-1",
      rule_code: "RF_FEVER_HIGH",
      level: "urgent",
      priority: 10,
      is_red_flag: true,
      message_key: "triage.urgent.fever",
      condition: {
        source: "metric",
        key: "temp_c",
        op: ">=",
        value: 38.5,
      },
    },
  ],
  faq: [
    {
      key: "missed_dose",
      title: "Пропустил приём",
      keywords: ["пропустил", "забыл"],
      answer: "Не удваивайте дозу, свяжитесь с врачом через кнопку в меню.",
    },
  ],
  educational_cards: [
    {
      key: "recovery_basics",
      title: "Памятка по восстановлению",
      body: "Соблюдайте щадящий режим.",
      keywords: ["режим"],
    },
  ],
};

export const MOCK_PROTOCOL_DETAIL: ProtocolTemplateDetail = {
  id: "tpl-1",
  slug: "post_op_recovery",
  title: "Послеоперационное наблюдение",
  specialty: "Хирургия",
  version: "1.0",
  is_system: true,
  is_illustrative: true,
  created_at: "2026-11-01T00:00:00Z",
  body: {
    slug: "post_op_recovery",
    title: "Послеоперационное наблюдение",
    specialty: "Хирургия",
    version: "1.0",
    is_illustrative: true,
    disclaimer: "Иллюстративный протокол",
    default_timezone: "Europe/Moscow",
    triage_default_level: "ok",
    red_flag_keywords: ["кровь", "задыхаюсь"],
    plan_items: [
      {
        key: "post_op_med",
        kind: "medication",
        title: "Шаблонный препарат (утро)",
        instructions: "Принимать после еды по схеме шаблона",
        window_minutes: 90,
        schedule: {
          times: ["08:30"],
          interval_hours: null,
          anchor_time: null,
          days_of_week: [1, 2, 3, 4, 5, 6, 7],
          duration_days: 14,
          start_on: null,
          end_on: null,
        },
        remind_policy: {
          repeat_count: 2,
          repeat_every_min: 20,
          max_snoozes: 2,
          snooze_minutes: 15,
        },
        escalation_policy: {
          consecutive_misses: 3,
          rate_threshold: 0.7,
          rate_window_days: 7,
        },
      },
    ],
    metrics: [
      {
        key: "temp_c",
        title: "Температура тела",
        unit: "°C",
        min_value: 35.5,
        max_value: 37.5,
        schedule: {
          times: ["09:00"],
          interval_hours: null,
          anchor_time: null,
          days_of_week: [1, 2, 3, 4, 5, 6, 7],
          duration_days: 14,
          start_on: null,
          end_on: null,
        },
      },
    ],
    checkins: [
      {
        slug: "post_op_daily",
        title: "Ежедневный послеоперационный опрос",
        schedule: {
          times: ["19:00"],
          interval_hours: null,
          anchor_time: null,
          days_of_week: [1, 2, 3, 4, 5, 6, 7],
          duration_days: null,
          start_on: null,
          end_on: null,
        },
        questions: [
          {
            id: "pain_scale",
            type: "scale",
            text: "Оцените боль от 0 до 10",
            required: true,
            min: 0,
            max: 10,
            options: null,
          },
        ],
      },
    ],
    triage_rules: [
      {
        code: "RF_TEMPLATE_FEVER",
        level: "urgent",
        priority: 10,
        is_red_flag: true,
        message_key: "triage.urgent.template_fever",
        when: {
          source: "metric",
          key: "temp_c",
          op: ">=",
          value: 38.5,
        },
      },
    ],
    faq: [
      {
        key: "wound_care",
        title: "Уход за швом",
        keywords: ["шов", "повязка"],
        answer: "Держите повязку сухой и чистой.",
      },
    ],
    educational_cards: [
      {
        key: "post_op_card",
        title: "Режим после операции",
        body: "Ограничьте физические нагрузки.",
        keywords: ["нагрузка"],
      },
    ],
  },
};

export function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export function asRequest(
  input: Parameters<typeof globalThis.fetch>[0],
): Request {
  if (input instanceof Request) {
    return input;
  }
  throw new Error("Expected Request object");
}

export function getUrl(request: Request): URL {
  return new URL(request.url, "http://localhost");
}

export function createTestQueryClient(): QueryClient {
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

export function renderApp(initialPath: string) {
  const queryClient = createTestQueryClient();
  const tree = createElement(
    QueryClientProvider,
    { client: queryClient },
    createElement(
      MemoryRouter,
      {
        initialEntries: [initialPath],
        future: { v7_startTransition: true, v7_relativeSplatPath: true },
      },
      createElement(AuthProvider, null, createElement(AppRoutes)),
    ),
  );
  const result = render(tree);
  return { ...result, queryClient };
}

export function collectObjectKeys(
  value: unknown,
  keys: string[] = [],
): string[] {
  if (Array.isArray(value)) {
    for (const item of value) {
      collectObjectKeys(item, keys);
    }
    return keys;
  }
  if (typeof value === "object" && value !== null) {
    for (const [k, v] of Object.entries(value)) {
      keys.push(k);
      collectObjectKeys(v, keys);
    }
  }
  return keys;
}
