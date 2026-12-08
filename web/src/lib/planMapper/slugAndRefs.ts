import type {
  ConditionNodeInput,
  ConditionNodeOutput,
  ReferencedKeysResult,
} from "./types";

export const ALL_WEEKDAYS = [1, 2, 3, 4, 5, 6, 7];
export const KEY_PATTERN = /^[a-z0-9_]{1,64}$/;
export const CHECKIN_SLUG_PATTERN = /^[a-z0-9_]{2,64}$/;
export const TIME_HHMM_PATTERN = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
export const DATE_ISO_PATTERN = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;

const CYRILLIC_TRANSLIT: Record<string, string> = {
  а: "a",
  б: "b",
  в: "v",
  г: "g",
  д: "d",
  е: "e",
  ё: "yo",
  ж: "zh",
  з: "z",
  и: "i",
  й: "y",
  к: "k",
  л: "l",
  м: "m",
  н: "n",
  о: "o",
  п: "p",
  р: "r",
  с: "s",
  т: "t",
  у: "u",
  ф: "f",
  х: "kh",
  ц: "ts",
  ч: "ch",
  ш: "sh",
  щ: "shch",
  ъ: "",
  ы: "y",
  ь: "",
  э: "e",
  ю: "yu",
  я: "ya",
};

let draftCounter = 0;

export function nextLocalId(prefix: string): string {
  draftCounter += 1;
  return `${prefix}-${draftCounter}`;
}

function sanitizeKeyBase(raw: string): string {
  const lower = raw.toLowerCase();
  let transliterated = "";
  for (const ch of lower) {
    const mapped = CYRILLIC_TRANSLIT[ch];
    transliterated += mapped !== undefined ? mapped : ch;
  }
  return transliterated
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .replace(/_+/g, "_");
}

export function slugifyRuToKey(
  title: string,
  existingKeys: ReadonlySet<string> | ReadonlyArray<string>,
  fallbackPrefix: string,
): string {
  const existingSet =
    existingKeys instanceof Set ? existingKeys : new Set(existingKeys);
  const rawPrefix = sanitizeKeyBase(fallbackPrefix);
  const safePrefix = rawPrefix.length >= 2 ? rawPrefix : "item";

  let base = sanitizeKeyBase(title);
  if (base.length === 0) {
    base = safePrefix;
  } else if (base.length < 2) {
    base = `${safePrefix}_${base}`;
  }

  const maxBaseLen = 56;
  const trimmedBase =
    base.slice(0, maxBaseLen).replace(/_+$/g, "") || safePrefix;

  if (!existingSet.has(trimmedBase)) {
    return trimmedBase;
  }

  let suffix = 2;
  while (existingSet.has(`${trimmedBase}_${suffix}`)) {
    suffix += 1;
  }
  return `${trimmedBase}_${suffix}`;
}

function collectReferencedKeysFromNode(
  node: ConditionNodeInput | ConditionNodeOutput,
  result: ReferencedKeysResult,
): void {
  if ("all" in node) {
    for (const child of node.all) {
      collectReferencedKeysFromNode(child, result);
    }
    return;
  }
  if ("any" in node) {
    for (const child of node.any) {
      collectReferencedKeysFromNode(child, result);
    }
    return;
  }
  if ("not" in node) {
    collectReferencedKeysFromNode(node.not, result);
    return;
  }

  if (node.source === "metric") {
    result.metricKeys.add(node.key);
    return;
  }

  if (node.source === "answer") {
    result.answerKeys.add(node.key);
    let optionSet = result.answerOptionValues.get(node.key);
    const ensureOptionSet = () => {
      if (!optionSet) {
        optionSet = new Set<string>();
        result.answerOptionValues.set(node.key, optionSet);
      }
      return optionSet;
    };

    if (node.op === "==" || node.op === "!=") {
      if (typeof node.value === "string") {
        ensureOptionSet().add(node.value);
      }
    } else if (node.op === "in" && Array.isArray(node.value)) {
      for (const entry of node.value) {
        if (typeof entry === "string") {
          ensureOptionSet().add(entry);
        }
      }
    }
  }
}

export function extractReferencedKeys(
  triageRules: ReadonlyArray<{ when: ConditionNodeInput | ConditionNodeOutput }>,
): ReferencedKeysResult {
  const result: ReferencedKeysResult = {
    answerKeys: new Set<string>(),
    metricKeys: new Set<string>(),
    answerOptionValues: new Map<string, Set<string>>(),
  };

  for (const rule of triageRules) {
    collectReferencedKeysFromNode(rule.when, result);
  }

  return result;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function asString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

export function asFiniteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function asStrictInt(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) ? value : null;
}

export function asBoolean(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

export function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  const result: string[] = [];
  for (const item of value) {
    if (typeof item === "string") {
      result.push(item);
    }
  }
  return result;
}

export function asWeekdayArray(value: unknown): number[] {
  if (!Array.isArray(value)) {
    return [...ALL_WEEKDAYS];
  }
  const seen = new Set<number>();
  for (const item of value) {
    if (
      typeof item === "number" &&
      Number.isInteger(item) &&
      item >= 1 &&
      item <= 7
    ) {
      seen.add(item);
    }
  }
  if (seen.size === 0) {
    return [...ALL_WEEKDAYS];
  }
  return Array.from(seen).sort((a, b) => a - b);
}

export function asIsoDateOrNull(value: unknown): string | null {
  if (typeof value === "string" && DATE_ISO_PATTERN.test(value)) {
    return value;
  }
  return null;
}

export function splitCommaList(raw: string): string[] {
  return raw
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part.length > 0);
}

export function parseStrictIntegerString(raw: string): number | null {
  const trimmed = raw.trim();
  if (!/^-?\d+$/.test(trimmed)) {
    return null;
  }
  const value = Number.parseInt(trimmed, 10);
  return Number.isSafeInteger(value) ? value : null;
}

export function parseFiniteFloatString(raw: string): number | null {
  const trimmed = raw.trim().replace(",", ".");
  if (trimmed.length === 0) {
    return null;
  }
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
}
