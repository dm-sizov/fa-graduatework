import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { formatMetricValueWithUnit } from "./clinical";
import type {
  CheckinDraft,
  ConditionNodeInput,
  MetricDraft,
} from "./planMapper";

export interface QuestionLookupEntry {
  text: string;
  optionLabels: Map<string, string>;
}

export interface MetricLookupEntry {
  title: string;
  unit: string;
}

function formatScalarValue(
  value: boolean | number | string,
  questionLookup?: QuestionLookupEntry,
  unit?: string,
): string {
  if (typeof value === "boolean") {
    return value
      ? PLAN_EDITOR_RU.triageRules.boolYes
      : PLAN_EDITOR_RU.triageRules.boolNo;
  }
  if (typeof value === "string") {
    const resolved = questionLookup?.optionLabels.get(value) ?? value;
    return unit ? formatMetricValueWithUnit(resolved, unit) : resolved;
  }
  return unit ? formatMetricValueWithUnit(value, unit) : String(value);
}

function compactQuestionSubject(rawText: string): string {
  let cleaned = rawText.trim().replace(/[:?]+$/, "");
  cleaned = cleaned.replace(/,\s*например\b.*$/i, "");
  cleaned = cleaned.replace(/\s+от\s+\d+\s*\([^)]*\)\s*до\s+\d+\s*\([^)]*\)/i, "");
  cleaned = cleaned.replace(/^(?:Укажите|Оцените|Отметьте|Введите)\s+/i, "");
  cleaned = cleaned.trim().replace(/[:?]+$/, "");
  if (cleaned.length === 0) {
    return rawText.trim();
  }
  return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

function deduplicateClauses(clauses: ReadonlyArray<string>): string[] {
  const seen = new Set<string>();
  const unique: string[] = [];
  for (const clause of clauses) {
    if (!seen.has(clause)) {
      seen.add(clause);
      unique.push(clause);
    }
  }
  return unique;
}

function formatConditionSummary(
  node: ConditionNodeInput,
  questionMap: ReadonlyMap<string, QuestionLookupEntry>,
  metricMap: ReadonlyMap<string, MetricLookupEntry>,
  isRoot = false,
): string {
  if ("all" in node) {
    const uniqueParts = deduplicateClauses(
      node.all.map((child) =>
        formatConditionSummary(child, questionMap, metricMap, false),
      ),
    );
    return uniqueParts.join(PLAN_EDITOR_RU.triageRules.andJoiner);
  }
  if ("any" in node) {
    const uniqueParts = deduplicateClauses(
      node.any.map((child) =>
        formatConditionSummary(child, questionMap, metricMap, false),
      ),
    );
    const joined = uniqueParts.join(PLAN_EDITOR_RU.triageRules.orJoiner);
    return uniqueParts.length > 1 && !isRoot ? `(${joined})` : joined;
  }
  if ("not" in node) {
    return `${PLAN_EDITOR_RU.triageRules.notPrefix}(${formatConditionSummary(
      node.not,
      questionMap,
      metricMap,
      false,
    )})`;
  }

  let subject: string = PLAN_EDITOR_RU.triageRules.ruleSummaryFallback;
  let qLookup: QuestionLookupEntry | undefined;
  let unit = "";

  if (node.source === "answer") {
    qLookup = questionMap.get(node.key);
    const pairedMetric = metricMap.get(node.key);
    if (pairedMetric) {
      subject = pairedMetric.title;
      unit = pairedMetric.unit;
    } else {
      subject = qLookup?.text
        ? compactQuestionSubject(qLookup.text)
        : PLAN_EDITOR_RU.triageRules.answerFallback;
    }
  } else if (node.source === "metric") {
    const mLookup = metricMap.get(node.key);
    subject = mLookup?.title ?? PLAN_EDITOR_RU.triageRules.metricFallback;
    unit = mLookup?.unit ?? "";
  } else if (node.source === "adherence") {
    subject =
      node.key === "consecutive_missed" || node.key === "miss_streak"
        ? PLAN_EDITOR_RU.triageRules.missStreakLabel
        : PLAN_EDITOR_RU.triageRules.adherenceLabel;
  } else if (node.source === "flag") {
    subject = PLAN_EDITOR_RU.triageRules.flagLabel;
  }

  const opLabel =
    node.op === "=="
      ? "="
      : node.op === "!="
        ? "≠"
        : node.op === "in"
          ? PLAN_EDITOR_RU.triageRules.opIn
          : node.op;

  const formattedValue = Array.isArray(node.value)
    ? node.value
        .map((entry) => formatScalarValue(entry, qLookup, unit))
        .join(", ")
    : formatScalarValue(node.value, qLookup, unit);

  return `${subject} ${opLabel} ${formattedValue}`;
}

export function buildRuleDescriptions(
  checkins: ReadonlyArray<CheckinDraft>,
  metrics: ReadonlyArray<MetricDraft>,
  triageRules: ReadonlyArray<{ when: ConditionNodeInput }>,
): string[] {
  const questionMap = new Map<string, QuestionLookupEntry>();
  for (const checkin of checkins) {
    for (const question of checkin.questions) {
      const optionLabels = new Map<string, string>();
      for (const opt of question.options) {
        optionLabels.set(opt.value, opt.label);
      }
      questionMap.set(question.id, {
        text: question.text,
        optionLabels,
      });
    }
  }

  const metricMap = new Map<string, MetricLookupEntry>();
  for (const metric of metrics) {
    metricMap.set(metric.key, {
      title: metric.title,
      unit: metric.unit,
    });
  }

  return triageRules.map((rule) =>
    formatConditionSummary(rule.when, questionMap, metricMap, true),
  );
}
