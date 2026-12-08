import type { components } from "../../api/schema";
import type { PlanItemKind, TriageLevel } from "../../hooks/usePatients";

export type ScheduleSpec = components["schemas"]["ScheduleSpec"];
export type CheckinDefSpec = components["schemas"]["CheckinDefSpec"];
export type QuestionSpec = components["schemas"]["QuestionSpec"];
export type QuestionType = components["schemas"]["QuestionType"];
export type QuestionOptionSpec = components["schemas"]["QuestionOptionSpec"];
export type MetricDefSpec = components["schemas"]["MetricDefSpec"];
export type FaqItemSpec = components["schemas"]["FaqItemSpec"];
export type EducationalCardSpec = components["schemas"]["EducationalCardSpec"];
export type PlanItemSpec = components["schemas"]["PlanItemSpec"];
export type TriageRuleSpecInput = components["schemas"]["TriageRuleSpec-Input"];
export type TriageRuleSpecOutput = components["schemas"]["TriageRuleSpec-Output"];
export type ConditionLeaf = components["schemas"]["ConditionLeaf"];
export type ConditionOperator = components["schemas"]["ConditionOperator"];
export type ConditionSource = components["schemas"]["ConditionSource"];
export type ConditionNodeInput = TriageRuleSpecInput["when"];
export type ConditionNodeOutput = TriageRuleSpecOutput["when"];
export type ConditionScalar = boolean | number | string;

export type ScheduleMode = "times" | "interval";

export interface PlanItemDraft {
  localId: string;
  key: string | null;
  kind: PlanItemKind;
  title: string;
  instructions: string;
  windowMinutes: string;
  scheduleMode: ScheduleMode;
  timesText: string;
  intervalHours: string;
  anchorTime: string;
  daysOfWeek: number[];
  durationDays: string;
  startOn: string | null;
  endOn: string | null;
  repeatCount: string;
  repeatEveryMin: string;
  maxSnoozes: string;
  snoozeMinutes: string;
  consecutiveMisses: string;
  rateThreshold: string;
  rateWindowDays: string;
}

export interface MetricDraft {
  localId: string;
  key: string;
  autoKey?: boolean;
  title: string;
  unit: string;
  minValue: string;
  maxValue: string;
  timesText: string;
  scheduleDaysOfWeek: number[];
  scheduleIntervalHours: number | null;
  scheduleAnchorTime: string | null;
  scheduleDurationDays: number | null;
  scheduleStartOn: string | null;
  scheduleEndOn: string | null;
}

export interface FaqDraft {
  localId: string;
  key: string;
  autoKey?: boolean;
  title: string;
  keywordsText: string;
  answer: string;
}

export interface QuestionOptionDraft {
  localId: string;
  value: string;
  label: string;
  autoValue?: boolean;
}

export interface QuestionDraft {
  localId: string;
  id: string;
  autoId?: boolean;
  text: string;
  type: QuestionType;
  required: boolean;
  min: string;
  max: string;
  options: QuestionOptionDraft[];
}

export interface CheckinDraft {
  localId: string;
  enabled: boolean;
  slug: string;
  autoSlug?: boolean;
  title: string;
  scheduleTimes: string;
  scheduleDays: number[];
  scheduleIntervalHours: number | null;
  scheduleAnchorTime: string | null;
  scheduleDurationDays: number | null;
  scheduleStartOn: string | null;
  scheduleEndOn: string | null;
  questions: QuestionDraft[];
}

export interface EducationalCardDraft {
  localId: string;
  key: string;
  autoKey?: boolean;
  title: string;
  keywordsText: string;
  body: string;
}

export interface PlanDraft {
  templateId: string | null;
  changeNote: string;
  items: PlanItemDraft[];
  metrics: MetricDraft[];
  faq: FaqDraft[];
  checkins: CheckinDraft[];
  triageDefaultLevel: TriageLevel;
  triageRules: TriageRuleSpecInput[];
  educationalCards: EducationalCardDraft[];
  redFlagKeywords: string[];
}

export interface ReferencedKeysResult {
  answerKeys: Set<string>;
  metricKeys: Set<string>;
  answerOptionValues: Map<string, Set<string>>;
}

export interface PlanValidationResult {
  isValid: boolean;
  summaryErrors: string[];
  fieldErrors: Record<string, string>;
}
