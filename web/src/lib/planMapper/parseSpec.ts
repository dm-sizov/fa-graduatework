import {
  ALL_WEEKDAYS,
  TIME_HHMM_PATTERN,
  asBoolean,
  asFiniteNumber,
  asIsoDateOrNull,
  asStrictInt,
  asString,
  asStringArray,
  asWeekdayArray,
  isRecord,
  nextLocalId,
} from "./slugAndRefs";
import type {
  ConditionLeaf,
  ConditionNodeInput,
  ConditionNodeOutput,
  ConditionOperator,
  ConditionScalar,
  ConditionSource,
  EducationalCardDraft,
  FaqDraft,
  QuestionDraft,
  QuestionOptionSpec,
  QuestionSpec,
  QuestionType,
  ScheduleSpec,
} from "./types";

function isQuestionType(value: unknown): value is QuestionType {
  return (
    value === "scale" ||
    value === "bool" ||
    value === "number" ||
    value === "choice" ||
    value === "text"
  );
}

function isConditionSource(value: unknown): value is ConditionSource {
  return (
    value === "answer" ||
    value === "metric" ||
    value === "adherence" ||
    value === "flag"
  );
}

function isConditionOperator(value: unknown): value is ConditionOperator {
  return (
    value === "==" ||
    value === "!=" ||
    value === "<" ||
    value === "<=" ||
    value === ">" ||
    value === ">=" ||
    value === "in"
  );
}

function isConditionScalar(value: unknown): value is ConditionScalar {
  if (typeof value === "boolean" || typeof value === "string") {
    return true;
  }
  return typeof value === "number" && Number.isFinite(value);
}

function parseConditionValue(
  value: unknown,
): ConditionLeaf["value"] | null {
  if (isConditionScalar(value)) {
    return value;
  }
  if (Array.isArray(value)) {
    const items: ConditionScalar[] = [];
    for (const entry of value) {
      if (!isConditionScalar(entry)) {
        return null;
      }
      items.push(entry);
    }
    return items;
  }
  return null;
}

export function parseConditionNode(value: unknown): ConditionNodeInput | null {
  if (!isRecord(value)) {
    return null;
  }

  if (Array.isArray(value["all"])) {
    const children: ConditionNodeInput[] = [];
    for (const child of value["all"]) {
      const parsed = parseConditionNode(child);
      if (!parsed) {
        return null;
      }
      children.push(parsed);
    }
    if (children.length === 0) {
      return null;
    }
    return { all: children };
  }

  if (Array.isArray(value["any"])) {
    const children: ConditionNodeInput[] = [];
    for (const child of value["any"]) {
      const parsed = parseConditionNode(child);
      if (!parsed) {
        return null;
      }
      children.push(parsed);
    }
    if (children.length === 0) {
      return null;
    }
    return { any: children };
  }

  if ("not" in value) {
    const parsed = parseConditionNode(value["not"]);
    if (!parsed) {
      return null;
    }
    return { not: parsed };
  }

  const source = value["source"];
  const key = asString(value["key"]);
  const op = value["op"];
  const condValue = parseConditionValue(value["value"]);

  if (
    !isConditionSource(source) ||
    !key ||
    !isConditionOperator(op) ||
    condValue === null
  ) {
    return null;
  }

  return {
    source,
    key,
    op,
    value: condValue,
  };
}

export function convertConditionOutputToInput(
  node: ConditionNodeOutput,
): ConditionNodeInput {
  if ("all" in node) {
    return { all: node.all.map(convertConditionOutputToInput) };
  }
  if ("any" in node) {
    return { any: node.any.map(convertConditionOutputToInput) };
  }
  if ("not" in node) {
    return { not: convertConditionOutputToInput(node.not) };
  }
  return {
    source: node.source,
    key: node.key,
    op: node.op,
    value: Array.isArray(node.value) ? [...node.value] : node.value,
  };
}

export function parseScheduleRecord(raw: unknown): ScheduleSpec {
  if (!isRecord(raw)) {
    return {
      times: ["09:00"],
      interval_hours: null,
      anchor_time: null,
      days_of_week: [...ALL_WEEKDAYS],
      duration_days: null,
      start_on: null,
      end_on: null,
    };
  }

  const rawTimes = asStringArray(raw["times"]).filter((t) =>
    TIME_HHMM_PATTERN.test(t),
  );
  const intervalHours = asStrictInt(raw["interval_hours"]);
  const anchorTime = asString(raw["anchor_time"]);
  const daysOfWeek = asWeekdayArray(raw["days_of_week"]);
  const durationDays = asStrictInt(raw["duration_days"]);
  const startOn = asIsoDateOrNull(raw["start_on"]);
  const endOn = asIsoDateOrNull(raw["end_on"]);

  if (
    rawTimes.length === 0 &&
    intervalHours !== null &&
    intervalHours >= 1 &&
    intervalHours <= 24 &&
    anchorTime !== null &&
    TIME_HHMM_PATTERN.test(anchorTime)
  ) {
    return {
      times: [],
      interval_hours: intervalHours,
      anchor_time: anchorTime,
      days_of_week: daysOfWeek,
      duration_days: durationDays,
      start_on: startOn,
      end_on: endOn,
    };
  }

  return {
    times: rawTimes.length > 0 ? Array.from(new Set(rawTimes)) : ["09:00"],
    interval_hours: null,
    anchor_time: null,
    days_of_week: daysOfWeek,
    duration_days: durationDays,
    start_on: startOn,
    end_on: endOn,
  };
}

export function parseQuestionSpec(raw: unknown): QuestionSpec | null {
  if (!isRecord(raw)) {
    return null;
  }
  const id = asString(raw["id"]);
  const type = raw["type"];
  const text = asString(raw["text"]);
  const required = asBoolean(raw["required"]) ?? true;

  if (!id || !isQuestionType(type) || !text) {
    return null;
  }

  if (type === "scale" || type === "number") {
    const min = asFiniteNumber(raw["min"]);
    const max = asFiniteNumber(raw["max"]);
    if (min === null || max === null) {
      return null;
    }
    return {
      id,
      type,
      text,
      required,
      min,
      max,
      options: null,
    };
  }

  if (type === "choice") {
    const rawOptions = raw["options"];
    if (!Array.isArray(rawOptions)) {
      return null;
    }
    const options: QuestionOptionSpec[] = [];
    for (const item of rawOptions) {
      if (!isRecord(item)) {
        continue;
      }
      const value = asString(item["value"]);
      const label = asString(item["label"]);
      if (value && label) {
        options.push({ value, label });
      }
    }
    if (options.length < 2) {
      return null;
    }
    return {
      id,
      type,
      text,
      required,
      min: null,
      max: null,
      options,
    };
  }

  return {
    id,
    type: type === "text" ? "text" : "bool",
    text,
    required,
    min: null,
    max: null,
    options: null,
  };
}

export function questionSpecToDraft(question: QuestionSpec): QuestionDraft {
  return {
    localId: nextLocalId("question"),
    id: question.id,
    autoId: false,
    text: question.text,
    type: question.type,
    required: question.required,
    min:
      question.min !== null && question.min !== undefined
        ? String(question.min)
        : "",
    max:
      question.max !== null && question.max !== undefined
        ? String(question.max)
        : "",
    options: question.options
      ? question.options.map((opt) => ({
          localId: nextLocalId("option"),
          value: opt.value,
          label: opt.label,
          autoValue: false,
        }))
      : [],
  };
}

export function parseEducationalCardDrafts(
  rawList: ReadonlyArray<Record<string, unknown>>,
): EducationalCardDraft[] {
  const result: EducationalCardDraft[] = [];
  for (const raw of rawList) {
    const key = asString(raw["key"]);
    const title = asString(raw["title"]);
    const body = asString(raw["body"]);
    if (!key || !title || !body) {
      continue;
    }
    const keywords = asStringArray(raw["keywords"])
      .map((kw) => kw.trim())
      .filter((kw) => kw.length > 0);
    result.push({
      localId: nextLocalId("card"),
      key,
      autoKey: false,
      title,
      keywordsText: keywords.join(", "),
      body,
    });
  }
  return result;
}

export function parseFaqDrafts(
  rawList: ReadonlyArray<Record<string, unknown>>,
): FaqDraft[] {
  const result: FaqDraft[] = [];
  for (const raw of rawList) {
    const key = asString(raw["key"]) ?? "";
    const title = asString(raw["title"]) ?? "";
    const answer = asString(raw["answer"]) ?? "";
    const keywords = asStringArray(raw["keywords"])
      .map((kw) => kw.trim())
      .filter((kw) => kw.length > 0);
    result.push({
      localId: nextLocalId("faq"),
      key,
      autoKey: false,
      title,
      keywordsText: keywords.join(", "),
      answer,
    });
  }
  return result;
}
