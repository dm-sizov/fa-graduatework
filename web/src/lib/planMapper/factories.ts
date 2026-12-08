import { PLAN_EDITOR_RU } from "../../i18n/planEditor";
import { ALL_WEEKDAYS, nextLocalId } from "./slugAndRefs";
import type {
  CheckinDraft,
  EducationalCardDraft,
  FaqDraft,
  MetricDraft,
  PlanDraft,
  PlanItemDraft,
  QuestionDraft,
  QuestionOptionDraft,
  QuestionType,
} from "./types";

export function createDefaultPlanItemDraft(): PlanItemDraft {
  return {
    localId: nextLocalId("item"),
    key: null,
    kind: "medication",
    title: "",
    instructions: "",
    windowMinutes: "90",
    scheduleMode: "times",
    timesText: "08:00",
    intervalHours: "8",
    anchorTime: "08:00",
    daysOfWeek: [...ALL_WEEKDAYS],
    durationDays: "",
    startOn: null,
    endOn: null,
    repeatCount: "2",
    repeatEveryMin: "20",
    maxSnoozes: "2",
    snoozeMinutes: "15",
    consecutiveMisses: "3",
    rateThreshold: "0.7",
    rateWindowDays: "7",
  };
}

export function duplicatePlanItemDraft(item: PlanItemDraft): PlanItemDraft {
  const trimmedTitle = item.title.trim();
  const copySuffix = ` ${PLAN_EDITOR_RU.items.copySuffix}`;
  const copiedTitle =
    trimmedTitle.length > 0
      ? `${trimmedTitle.slice(0, 160 - copySuffix.length)}${copySuffix}`
      : "";
  return {
    ...item,
    localId: nextLocalId("item"),
    key: null,
    title: copiedTitle,
    daysOfWeek: [...item.daysOfWeek],
  };
}

export function createEmptyMetricDraft(): MetricDraft {
  return {
    localId: nextLocalId("metric"),
    key: "",
    autoKey: true,
    title: "",
    unit: "",
    minValue: "",
    maxValue: "",
    timesText: "",
    scheduleDaysOfWeek: [...ALL_WEEKDAYS],
    scheduleIntervalHours: null,
    scheduleAnchorTime: null,
    scheduleDurationDays: null,
    scheduleStartOn: null,
    scheduleEndOn: null,
  };
}

export function createEmptyFaqDraft(): FaqDraft {
  return {
    localId: nextLocalId("faq"),
    key: "",
    autoKey: true,
    title: "",
    keywordsText: "",
    answer: "",
  };
}

export function createEmptyQuestionOptionDraft(): QuestionOptionDraft {
  return {
    localId: nextLocalId("option"),
    value: "",
    label: "",
    autoValue: true,
  };
}

export function createEmptyQuestionDraft(
  type: QuestionType = "bool",
): QuestionDraft {
  return {
    localId: nextLocalId("question"),
    id: "",
    autoId: true,
    text: "",
    type,
    required: true,
    min: type === "scale" ? "1" : type === "number" ? "0" : "",
    max: type === "scale" ? "10" : type === "number" ? "100" : "",
    options:
      type === "choice"
        ? [createEmptyQuestionOptionDraft(), createEmptyQuestionOptionDraft()]
        : [],
  };
}

export function createEmptyCheckinDraft(): CheckinDraft {
  return {
    localId: nextLocalId("checkin"),
    enabled: true,
    slug: "",
    autoSlug: true,
    title: "",
    scheduleTimes: "20:00",
    scheduleDays: [...ALL_WEEKDAYS],
    scheduleIntervalHours: null,
    scheduleAnchorTime: null,
    scheduleDurationDays: null,
    scheduleStartOn: null,
    scheduleEndOn: null,
    questions: [createEmptyQuestionDraft("bool")],
  };
}

export function createEmptyEducationalCardDraft(): EducationalCardDraft {
  return {
    localId: nextLocalId("card"),
    key: "",
    autoKey: true,
    title: "",
    keywordsText: "",
    body: "",
  };
}

export function createEmptyPlanDraft(
  templateId: string | null = null,
): PlanDraft {
  return {
    templateId,
    changeNote: "",
    items: [createDefaultPlanItemDraft()],
    metrics: [],
    faq: [],
    checkins: [],
    triageDefaultLevel: "ok",
    triageRules: [],
    educationalCards: [],
    redFlagKeywords: [],
  };
}
