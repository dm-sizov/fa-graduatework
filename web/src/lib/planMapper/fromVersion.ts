import type { PlanVersionDetail, ProtocolSpec } from "../../hooks/usePatients";
import { createDefaultPlanItemDraft } from "./factories";
import {
  convertConditionOutputToInput,
  parseConditionNode,
  parseEducationalCardDrafts,
  parseFaqDrafts,
  parseQuestionSpec,
  parseScheduleRecord,
  questionSpecToDraft,
} from "./parseSpec";
import {
  ALL_WEEKDAYS,
  asFiniteNumber,
  asStrictInt,
  isRecord,
  nextLocalId,
} from "./slugAndRefs";
import type {
  CheckinDraft,
  EducationalCardDraft,
  FaqDraft,
  MetricDraft,
  PlanDraft,
  PlanItemDraft,
  QuestionDraft,
  ScheduleMode,
  ScheduleSpec,
  TriageRuleSpecInput,
} from "./types";

function scheduleToDraftFields(schedule: ScheduleSpec) {
  const isInterval =
    schedule.times.length === 0 &&
    schedule.interval_hours !== null &&
    schedule.interval_hours !== undefined &&
    Boolean(schedule.anchor_time);

  return {
    scheduleMode: (isInterval ? "interval" : "times") as ScheduleMode,
    timesText: schedule.times.join(", "),
    intervalHours:
      schedule.interval_hours !== null && schedule.interval_hours !== undefined
        ? String(schedule.interval_hours)
        : "8",
    anchorTime: schedule.anchor_time ?? "08:00",
    daysOfWeek:
      schedule.days_of_week.length > 0
        ? [...schedule.days_of_week].sort((a, b) => a - b)
        : [...ALL_WEEKDAYS],
    durationDays:
      schedule.duration_days !== null && schedule.duration_days !== undefined
        ? String(schedule.duration_days)
        : "",
    startOn: schedule.start_on ?? null,
    endOn: schedule.end_on ?? null,
  };
}

export function planVersionToDraft(
  version: PlanVersionDetail,
  templateId: string | null,
): PlanDraft {
  const items: PlanItemDraft[] = version.items.map((item) => {
    const schedule = parseScheduleRecord(item.schedule);
    const scheduleFields = scheduleToDraftFields(schedule);

    const remind = isRecord(item.remind_policy) ? item.remind_policy : {};
    const escalation = isRecord(item.escalation_policy)
      ? item.escalation_policy
      : {};

    const repeatCount = asStrictInt(remind["repeat_count"]) ?? 2;
    const repeatEveryMin = asStrictInt(remind["repeat_every_min"]) ?? 20;
    const maxSnoozes = asStrictInt(remind["max_snoozes"]) ?? 2;
    const snoozeMinutes = asStrictInt(remind["snooze_minutes"]) ?? 15;

    const consecutiveMisses = asStrictInt(escalation["consecutive_misses"]) ?? 3;
    const rateThreshold = asFiniteNumber(escalation["rate_threshold"]) ?? 0.7;
    const rateWindowDays = asStrictInt(escalation["rate_window_days"]) ?? 7;

    return {
      localId: nextLocalId("item"),
      key: null,
      kind: item.kind,
      title: item.title,
      instructions: item.instructions,
      windowMinutes: String(item.window_minutes),
      ...scheduleFields,
      repeatCount: String(repeatCount),
      repeatEveryMin: String(repeatEveryMin),
      maxSnoozes: String(maxSnoozes),
      snoozeMinutes: String(snoozeMinutes),
      consecutiveMisses: String(consecutiveMisses),
      rateThreshold: String(rateThreshold),
      rateWindowDays: String(rateWindowDays),
    };
  });

  const metrics: MetricDraft[] = version.metrics.map((metric) => {
    const schedule =
      metric.schedule && isRecord(metric.schedule)
        ? parseScheduleRecord(metric.schedule)
        : null;
    return {
      localId: nextLocalId("metric"),
      key: metric.key,
      autoKey: false,
      title: metric.title,
      unit: metric.unit,
      minValue: String(metric.min_value),
      maxValue: String(metric.max_value),
      timesText: schedule ? schedule.times.join(", ") : "",
      scheduleDaysOfWeek: schedule ? [...schedule.days_of_week] : [...ALL_WEEKDAYS],
      scheduleIntervalHours: schedule?.interval_hours ?? null,
      scheduleAnchorTime: schedule?.anchor_time ?? null,
      scheduleDurationDays: schedule?.duration_days ?? null,
      scheduleStartOn: schedule?.start_on ?? null,
      scheduleEndOn: schedule?.end_on ?? null,
    };
  });

  const checkins: CheckinDraft[] = [];
  for (const checkin of version.checkins) {
    const parsedQuestions: QuestionDraft[] = [];
    for (const rawQuestion of checkin.questions) {
      const parsed = parseQuestionSpec(rawQuestion);
      if (parsed) {
        parsedQuestions.push(questionSpecToDraft(parsed));
      }
    }
    if (parsedQuestions.length > 0) {
      const schedule = parseScheduleRecord(checkin.schedule);
      checkins.push({
        localId: nextLocalId("checkin"),
        enabled: true,
        slug: checkin.slug,
        autoSlug: false,
        title: checkin.title,
        scheduleTimes: schedule.times.join(", "),
        scheduleDays: [...schedule.days_of_week],
        scheduleIntervalHours: schedule.interval_hours ?? null,
        scheduleAnchorTime: schedule.anchor_time ?? null,
        scheduleDurationDays: schedule.duration_days ?? null,
        scheduleStartOn: schedule.start_on ?? null,
        scheduleEndOn: schedule.end_on ?? null,
        questions: parsedQuestions,
      });
    }
  }

  const triageRules: TriageRuleSpecInput[] = [];
  for (const rule of version.triage_rules) {
    const parsedWhen = parseConditionNode(rule.condition);
    if (!parsedWhen) {
      continue;
    }
    triageRules.push({
      code: rule.rule_code,
      priority: rule.priority,
      is_red_flag: rule.is_red_flag,
      level: rule.level,
      message_key: rule.message_key,
      when: parsedWhen,
    });
  }

  return {
    templateId,
    changeNote: "",
    items: items.length > 0 ? items : [createDefaultPlanItemDraft()],
    metrics,
    faq: parseFaqDrafts(version.faq),
    checkins,
    triageDefaultLevel: version.triage_default_level,
    triageRules,
    educationalCards: parseEducationalCardDrafts(version.educational_cards),
    redFlagKeywords: [...version.red_flag_keywords],
  };
}

export function protocolSpecToDraft(
  spec: ProtocolSpec,
  templateId: string,
): PlanDraft {
  const items: PlanItemDraft[] = spec.plan_items.map((item) => {
    const scheduleFields = scheduleToDraftFields(item.schedule);
    return {
      localId: nextLocalId("item"),
      key: item.key ?? null,
      kind: item.kind,
      title: item.title,
      instructions: item.instructions,
      windowMinutes: String(item.window_minutes),
      ...scheduleFields,
      repeatCount: String(item.remind_policy.repeat_count),
      repeatEveryMin: String(item.remind_policy.repeat_every_min),
      maxSnoozes: String(item.remind_policy.max_snoozes),
      snoozeMinutes: String(item.remind_policy.snooze_minutes),
      consecutiveMisses: String(item.escalation_policy.consecutive_misses),
      rateThreshold: String(item.escalation_policy.rate_threshold),
      rateWindowDays: String(item.escalation_policy.rate_window_days),
    };
  });

  const metrics: MetricDraft[] = spec.metrics.map((metric) => ({
    localId: nextLocalId("metric"),
    key: metric.key,
    autoKey: false,
    title: metric.title,
    unit: metric.unit,
    minValue: String(metric.min_value),
    maxValue: String(metric.max_value),
    timesText: metric.schedule ? metric.schedule.times.join(", ") : "",
    scheduleDaysOfWeek: metric.schedule
      ? [...metric.schedule.days_of_week]
      : [...ALL_WEEKDAYS],
    scheduleIntervalHours: metric.schedule?.interval_hours ?? null,
    scheduleAnchorTime: metric.schedule?.anchor_time ?? null,
    scheduleDurationDays: metric.schedule?.duration_days ?? null,
    scheduleStartOn: metric.schedule?.start_on ?? null,
    scheduleEndOn: metric.schedule?.end_on ?? null,
  }));

  const faq: FaqDraft[] = spec.faq.map((entry) => ({
    localId: nextLocalId("faq"),
    key: entry.key,
    autoKey: false,
    title: entry.title,
    keywordsText: entry.keywords.join(", "),
    answer: entry.answer,
  }));

  const checkins: CheckinDraft[] = spec.checkins.map((checkin) => ({
    localId: nextLocalId("checkin"),
    enabled: true,
    slug: checkin.slug,
    autoSlug: false,
    title: checkin.title,
    scheduleTimes: checkin.schedule.times.join(", "),
    scheduleDays: [...checkin.schedule.days_of_week],
    scheduleIntervalHours: checkin.schedule.interval_hours ?? null,
    scheduleAnchorTime: checkin.schedule.anchor_time ?? null,
    scheduleDurationDays: checkin.schedule.duration_days ?? null,
    scheduleStartOn: checkin.schedule.start_on ?? null,
    scheduleEndOn: checkin.schedule.end_on ?? null,
    questions: checkin.questions.map((question) =>
      questionSpecToDraft(question),
    ),
  }));

  const triageRules: TriageRuleSpecInput[] = spec.triage_rules.map((rule) => ({
    code: rule.code,
    priority: rule.priority,
    is_red_flag: rule.is_red_flag,
    level: rule.level,
    message_key: rule.message_key,
    when: convertConditionOutputToInput(rule.when),
  }));

  const educationalCards: EducationalCardDraft[] = spec.educational_cards.map(
    (card) => ({
      localId: nextLocalId("card"),
      key: card.key,
      autoKey: false,
      title: card.title,
      keywordsText: card.keywords.join(", "),
      body: card.body,
    }),
  );

  return {
    templateId,
    changeNote: "",
    items: items.length > 0 ? items : [createDefaultPlanItemDraft()],
    metrics,
    faq,
    checkins,
    triageDefaultLevel: spec.triage_default_level,
    triageRules,
    educationalCards,
    redFlagKeywords: [...spec.red_flag_keywords],
  };
}
