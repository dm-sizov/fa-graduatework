import type { CreatePlanVersionRequest } from "../../hooks/usePatients";
import {
  ALL_WEEKDAYS,
  KEY_PATTERN,
  TIME_HHMM_PATTERN,
  parseFiniteFloatString,
  parseStrictIntegerString,
  splitCommaList,
} from "./slugAndRefs";
import type {
  CheckinDefSpec,
  EducationalCardSpec,
  FaqItemSpec,
  MetricDefSpec,
  PlanDraft,
  PlanItemSpec,
  ScheduleSpec,
  TriageRuleSpecInput,
} from "./types";

export function draftToCreatePlanVersionRequest(
  draft: PlanDraft,
): CreatePlanVersionRequest {
  const items: PlanItemSpec[] = draft.items.map((item) => {
    const sortedDays = Array.from(new Set(item.daysOfWeek)).sort(
      (a, b) => a - b,
    );
    const parsedDuration =
      item.durationDays.trim().length > 0
        ? parseStrictIntegerString(item.durationDays)
        : null;

    const effectiveEndOn = parsedDuration !== null ? null : item.endOn;
    const schedule: ScheduleSpec =
      item.scheduleMode === "times"
        ? {
            times: splitCommaList(item.timesText),
            interval_hours: null,
            anchor_time: null,
            days_of_week: sortedDays,
            duration_days: parsedDuration,
            start_on: item.startOn,
            end_on: effectiveEndOn,
          }
        : {
            times: [],
            interval_hours: parseStrictIntegerString(item.intervalHours) ?? 8,
            anchor_time: item.anchorTime.trim(),
            days_of_week: sortedDays,
            duration_days: parsedDuration,
            start_on: item.startOn,
            end_on: effectiveEndOn,
          };

    const spec: PlanItemSpec = {
      kind: item.kind,
      title: item.title.trim(),
      instructions: item.instructions.trim(),
      schedule,
      window_minutes: parseStrictIntegerString(item.windowMinutes) ?? 90,
      remind_policy: {
        repeat_count: parseStrictIntegerString(item.repeatCount) ?? 2,
        repeat_every_min: parseStrictIntegerString(item.repeatEveryMin) ?? 20,
        max_snoozes: parseStrictIntegerString(item.maxSnoozes) ?? 2,
        snooze_minutes: parseStrictIntegerString(item.snoozeMinutes) ?? 15,
      },
      escalation_policy: {
        consecutive_misses:
          parseStrictIntegerString(item.consecutiveMisses) ?? 3,
        rate_threshold: parseFiniteFloatString(item.rateThreshold) ?? 0.7,
        rate_window_days: parseStrictIntegerString(item.rateWindowDays) ?? 7,
      },
    };

    if (item.key !== null && KEY_PATTERN.test(item.key)) {
      spec.key = item.key;
    }

    return spec;
  });

  const metrics: MetricDefSpec[] = draft.metrics.map((metric) => {
    const times = splitCommaList(metric.timesText);
    let schedule: ScheduleSpec | null = null;
    if (times.length > 0) {
      schedule = {
        times,
        interval_hours: null,
        anchor_time: null,
        days_of_week:
          metric.scheduleDaysOfWeek.length > 0
            ? [...metric.scheduleDaysOfWeek]
            : [...ALL_WEEKDAYS],
        duration_days: metric.scheduleDurationDays,
        start_on: metric.scheduleStartOn,
        end_on: metric.scheduleEndOn,
      };
    } else if (
      metric.scheduleIntervalHours !== null &&
      metric.scheduleAnchorTime !== null
    ) {
      schedule = {
        times: [],
        interval_hours: metric.scheduleIntervalHours,
        anchor_time: metric.scheduleAnchorTime,
        days_of_week:
          metric.scheduleDaysOfWeek.length > 0
            ? [...metric.scheduleDaysOfWeek]
            : [...ALL_WEEKDAYS],
        duration_days: metric.scheduleDurationDays,
        start_on: metric.scheduleStartOn,
        end_on: metric.scheduleEndOn,
      };
    }

    return {
      key: metric.key.trim(),
      title: metric.title.trim(),
      unit: metric.unit.trim(),
      min_value: parseFiniteFloatString(metric.minValue) ?? 0,
      max_value: parseFiniteFloatString(metric.maxValue) ?? 1,
      schedule,
    };
  });

  const faq: FaqItemSpec[] = draft.faq.map((entry) => ({
    key: entry.key.trim(),
    title: entry.title.trim(),
    keywords: splitCommaList(entry.keywordsText),
    answer: entry.answer.trim(),
  }));

  const checkins: CheckinDefSpec[] = draft.checkins
    .filter((checkin) => checkin.enabled)
    .map((checkin) => {
      const times = splitCommaList(checkin.scheduleTimes);
      const sortedDays = Array.from(new Set(checkin.scheduleDays)).sort(
        (a, b) => a - b,
      );
      const daysOfWeek =
        sortedDays.length > 0 ? sortedDays : [...ALL_WEEKDAYS];

      const useInterval =
        times.length === 0 &&
        checkin.scheduleIntervalHours !== null &&
        checkin.scheduleIntervalHours >= 1 &&
        checkin.scheduleIntervalHours <= 24 &&
        checkin.scheduleAnchorTime !== null &&
        TIME_HHMM_PATTERN.test(checkin.scheduleAnchorTime);

      const schedule: ScheduleSpec = useInterval
        ? {
            times: [],
            interval_hours: checkin.scheduleIntervalHours,
            anchor_time: checkin.scheduleAnchorTime,
            days_of_week: daysOfWeek,
            duration_days: checkin.scheduleDurationDays,
            start_on: checkin.scheduleStartOn,
            end_on: checkin.scheduleEndOn,
          }
        : {
            times: times.length > 0 ? times : ["20:00"],
            interval_hours: null,
            anchor_time: null,
            days_of_week: daysOfWeek,
            duration_days: checkin.scheduleDurationDays,
            start_on: checkin.scheduleStartOn,
            end_on: checkin.scheduleEndOn,
          };

      return {
        slug: checkin.slug.trim(),
        title: checkin.title.trim(),
        schedule,
        questions: checkin.questions.map((question) => {
          if (question.type === "scale" || question.type === "number") {
            return {
              id: question.id.trim(),
              type: question.type,
              text: question.text.trim(),
              required: question.required,
              min: parseFiniteFloatString(question.min) ?? 0,
              max: parseFiniteFloatString(question.max) ?? 1,
              options: null,
            };
          }
          if (question.type === "choice") {
            return {
              id: question.id.trim(),
              type: question.type,
              text: question.text.trim(),
              required: question.required,
              min: null,
              max: null,
              options: question.options.map((opt) => ({
                value: opt.value.trim(),
                label: opt.label.trim(),
              })),
            };
          }
          return {
            id: question.id.trim(),
            type: question.type === "text" ? "text" : "bool",
            text: question.text.trim(),
            required: question.required,
            min: null,
            max: null,
            options: null,
          };
        }),
      };
    });

  const triageRules: TriageRuleSpecInput[] = draft.triageRules.map((rule) => ({
    code: rule.code,
    priority: rule.priority,
    is_red_flag: rule.is_red_flag,
    level: rule.level,
    message_key: rule.message_key,
    when: rule.when,
  }));

  const educationalCards: EducationalCardSpec[] = draft.educationalCards.map(
    (card) => ({
      key: card.key.trim(),
      title: card.title.trim(),
      body: card.body.trim(),
      keywords: splitCommaList(card.keywordsText),
    }),
  );

  return {
    template_id: draft.templateId,
    change_note: draft.changeNote.trim(),
    items,
    checkins,
    metrics,
    triage_default_level: draft.triageDefaultLevel,
    triage_rules: triageRules,
    red_flag_keywords: draft.redFlagKeywords
      .map((kw) => kw.trim())
      .filter((kw) => kw.length > 0),
    faq,
    educational_cards: educationalCards,
  };
}
