import { isApiError } from "../api/client";
import type { BadgeVariant } from "../components/ui";
import type {
  ConsultationOutcome,
  ConsultationSource,
  ConsultationStatus,
  EscalationStatus,
} from "../hooks/useClinicalWork";
import type {
  DoseLogEntryResponse,
  PatientStatus,
  PlanItemKind,
  TriageLevel,
  TriageSessionDetail,
} from "../hooks/usePatients";
import { RU } from "../i18n/ru";

export interface BadgeDescriptor {
  label: string;
  variant: BadgeVariant;
}

export const COMMON_TIMEZONES: ReadonlyArray<{ value: string; label: string }> =
  [
    { value: "Europe/Moscow", label: "Москва (UTC+3)" },
    { value: "Europe/Kaliningrad", label: "Калининград (UTC+2)" },
    { value: "Europe/Samara", label: "Самара (UTC+4)" },
    { value: "Asia/Yekaterinburg", label: "Екатеринбург (UTC+5)" },
    { value: "Asia/Omsk", label: "Омск (UTC+6)" },
    { value: "Asia/Krasnoyarsk", label: "Красноярск (UTC+7)" },
    { value: "Asia/Irkutsk", label: "Иркутск (UTC+8)" },
    { value: "Asia/Yakutsk", label: "Якутск (UTC+9)" },
    { value: "Asia/Vladivostok", label: "Владивосток (UTC+10)" },
    { value: "UTC", label: "UTC (UTC+0)" },
  ];

const TIMEZONE_LABELS = new Map(
  COMMON_TIMEZONES.map((entry) => [entry.value, entry.label]),
);

export function formatTimezoneLabel(tz: string): string {
  return TIMEZONE_LABELS.get(tz) ?? tz;
}

export function formatPercent(rate: number | null | undefined): string {
  if (rate === null || rate === undefined || !Number.isFinite(rate)) {
    return RU.common.noData;
  }
  const clamped = Math.min(1, Math.max(0, rate));
  return `${Math.round(clamped * 100)}%`;
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) {
    return RU.common.noData;
  }
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) {
    return iso;
  }
  return new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(parsed);
}

export function formatShortDate(isoOrDate: string): string {
  const parsed = new Date(isoOrDate);
  if (Number.isNaN(parsed.getTime())) {
    return isoOrDate;
  }
  return new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
  }).format(parsed);
}

export function formatMinutes(minutes: number | null | undefined): string {
  if (minutes === null || minutes === undefined || !Number.isFinite(minutes)) {
    return RU.common.noData;
  }
  const formatted = new Intl.NumberFormat("ru-RU", {
    maximumFractionDigits: 1,
  }).format(minutes);
  return `${formatted} мин`;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) {
    return RU.common.noData;
  }
  if (bytes < 1024) {
    return `${Math.round(bytes)} Б`;
  }
  if (bytes < 1024 * 1024) {
    const kb = new Intl.NumberFormat("ru-RU", {
      maximumFractionDigits: 1,
    }).format(bytes / 1024);
    return `${kb} КБ`;
  }
  const mb = new Intl.NumberFormat("ru-RU", {
    maximumFractionDigits: 1,
  }).format(bytes / (1024 * 1024));
  return `${mb} МБ`;
}

export function getTriageBadge(level: TriageLevel): BadgeDescriptor {
  switch (level) {
    case "ok":
      return { label: RU.triage.ok, variant: "ok" };
    case "watch":
      return { label: RU.triage.watch, variant: "watch" };
    case "contact_doctor":
      return { label: RU.triage.contact_doctor, variant: "contact_doctor" };
    case "urgent":
      return { label: RU.triage.urgent, variant: "urgent" };
  }
}

export function getTriageTriggerLabel(
  trigger: TriageSessionDetail["trigger"],
): string {
  return RU.triageTrigger[trigger];
}

export function getTriageReasonLabel(reason: string): string {
  switch (reason) {
    case "default":
      return RU.triageReason.default;
    case "rule_match":
      return RU.triageReason.rule_match;
    case "red_flag":
      return RU.triageReason.red_flag;
    case "insufficient_data":
      return RU.triageReason.insufficient_data;
    case "engine_error":
      return RU.triageReason.engine_error;
    default:
      return reason;
  }
}

export function getSkipReasonLabel(
  reason: string | null | undefined,
): string | null {
  if (!reason) {
    return null;
  }
  switch (reason) {
    case "forgot":
      return RU.skipReason.forgot;
    case "inconvenient_time":
      return RU.skipReason.inconvenient_time;
    case "side_effect":
      return RU.skipReason.side_effect;
    case "out_of_stock":
      return RU.skipReason.out_of_stock;
    default:
      return reason;
  }
}

export function getDoseStatusBadge(
  status: DoseLogEntryResponse["status"],
): BadgeDescriptor {
  switch (status) {
    case "taken":
      return { label: RU.doseStatus.taken, variant: "ok" };
    case "skipped":
      return { label: RU.doseStatus.skipped, variant: "watch" };
    case "snoozed":
      return { label: RU.doseStatus.snoozed, variant: "accent" };
    case "missed":
      return { label: RU.doseStatus.missed, variant: "urgent" };
    case "scheduled":
      return { label: RU.doseStatus.scheduled, variant: "neutral" };
    case "sent":
      return { label: RU.doseStatus.sent, variant: "accent" };
    case "cancelled":
      return { label: RU.doseStatus.cancelled, variant: "neutral" };
  }
}

const HIDDEN_ESCALATION_CONTEXT_KEYS = new Set([
  "triage_session_id",
  "streak_start_occurrence_id",
  "outbox_id",
  "consultation_id",
  "rule_ids",
]);

function isTriageTriggerValue(
  value: unknown,
): value is TriageSessionDetail["trigger"] {
  return (
    value === "checkin" ||
    value === "button" ||
    value === "metric" ||
    value === "free_text"
  );
}

function formatEscalationContextScalar(key: string, value: unknown): string {
  if (value === null || value === undefined) {
    return RU.common.noData;
  }
  if (key === "adherence_rate" && typeof value === "number") {
    return formatPercent(value);
  }
  if (
    key === "threshold" &&
    typeof value === "number" &&
    value > 0 &&
    value <= 1
  ) {
    return formatPercent(value);
  }
  if (key === "trigger" && isTriageTriggerValue(value)) {
    return getTriageTriggerLabel(value);
  }
  if (key === "source" && typeof value === "string") {
    return RU.escalations.contextSources[value] ?? value;
  }
  if (key === "error_code" && typeof value === "string") {
    const mapped = RU.escalations.contextErrorCodes[value];
    if (mapped) {
      return mapped;
    }
    if (/^TG_5\d\d$/.test(value)) {
      return RU.escalations.contextErrorCodes.TG_5xx ?? value;
    }
    return value;
  }
  if (typeof value === "boolean") {
    return value ? RU.common.yes : RU.common.no;
  }
  if (typeof value === "number" || typeof value === "string") {
    return String(value);
  }
  if (Array.isArray(value)) {
    return value
      .map((item) => formatEscalationContextScalar(key, item))
      .join(", ");
  }
  return RU.common.noData;
}

export interface EscalationContextEntry {
  key: string;
  label: string;
  value: string;
}

export function getEscalationContextEntries(
  context: Record<string, unknown>,
): EscalationContextEntry[] {
  const entries: EscalationContextEntry[] = [];
  for (const [key, value] of Object.entries(context)) {
    if (HIDDEN_ESCALATION_CONTEXT_KEYS.has(key) || key.endsWith("_id")) {
      continue;
    }
    const label = RU.escalations.contextLabels[key];
    if (!label) {
      continue;
    }
    entries.push({
      key,
      label,
      value: formatEscalationContextScalar(key, value),
    });
  }
  return entries;
}

export function getPatientStatusBadge(status: PatientStatus): BadgeDescriptor {
  switch (status) {
    case "active":
      return { label: RU.patientStatus.active, variant: "ok" };
    case "invited":
      return { label: RU.patientStatus.invited, variant: "accent" };
    case "paused":
      return { label: RU.patientStatus.paused, variant: "watch" };
    case "unreachable":
      return { label: RU.patientStatus.unreachable, variant: "contact_doctor" };
    case "withdrawn":
      return { label: RU.patientStatus.withdrawn, variant: "neutral" };
  }
}

export function getConsultationStatusBadge(
  status: ConsultationStatus,
): BadgeDescriptor {
  switch (status) {
    case "queued":
      return { label: RU.consultationStatus.queued, variant: "watch" };
    case "in_progress":
      return { label: RU.consultationStatus.in_progress, variant: "accent" };
    case "answered":
      return { label: RU.consultationStatus.answered, variant: "ok" };
    case "closed":
      return { label: RU.consultationStatus.closed, variant: "neutral" };
  }
}

export function getEscalationStatusBadge(
  status: EscalationStatus,
): BadgeDescriptor {
  switch (status) {
    case "open":
      return { label: RU.escalationStatusSingular.open, variant: "urgent" };
    case "ack":
      return { label: RU.escalationStatusSingular.ack, variant: "watch" };
    case "closed":
      return { label: RU.escalationStatusSingular.closed, variant: "neutral" };
  }
}

export function getEscalationReasonLabel(reason: string): string {
  switch (reason) {
    case "miss_streak":
      return RU.escalationReason.miss_streak;
    case "low_rate":
      return RU.escalationReason.low_rate;
    case "red_flag":
      return RU.escalationReason.red_flag;
    case "unreachable":
      return RU.escalationReason.unreachable;
    case "sla":
      return RU.escalationReason.sla;
    case "delivery_dead":
      return RU.escalationReason.delivery_dead;
    default:
      return reason;
  }
}

export function getConsultationSourceLabel(source: ConsultationSource): string {
  return RU.consultationSource[source];
}

export function getConsultationOutcomeLabel(
  outcome: ConsultationOutcome,
): string {
  return RU.consultationOutcome[outcome];
}

export function getPlanItemKindLabel(kind: PlanItemKind): string {
  return RU.planItemKind[kind];
}

const KNOWN_ERROR_MESSAGES: Record<string, string> = {
  CSRF_INVALID: RU.errors.CSRF_INVALID,
  CONSENT_REQUIRED: RU.errors.CONSENT_REQUIRED,
  FEATURE_DISABLED: RU.errors.FEATURE_DISABLED,
  INVALID_STATE_TRANSITION: RU.errors.INVALID_STATE_TRANSITION,
  PROTOCOL_VALIDATION_ERROR: RU.errors.PROTOCOL_VALIDATION_ERROR,
  VALIDATION_ERROR: RU.errors.VALIDATION_ERROR,
  NOT_FOUND: RU.errors.NOT_FOUND,
  CONFLICT: RU.errors.CONFLICT,
  RATE_LIMIT_EXCEEDED: RU.errors.RATE_LIMIT_EXCEEDED,
};

export function mapDomainErrorMessage(
  error: unknown,
  fallback: string,
): string {
  if (!isApiError(error)) {
    return fallback;
  }

  const mapped = KNOWN_ERROR_MESSAGES[error.code];
  if (mapped) {
    return mapped;
  }

  if (error.status === 401) {
    return RU.login.sessionCheckFailed;
  }
  if (error.status === 403) {
    return RU.errors.FORBIDDEN;
  }
  if (error.status === 404) {
    return RU.errors.NOT_FOUND;
  }
  if (error.status === 409) {
    return RU.errors.CONFLICT;
  }
  if (error.status === 422) {
    return RU.errors.VALIDATION_ERROR;
  }
  if (error.status === 429) {
    return RU.errors.RATE_LIMIT_EXCEEDED;
  }

  return fallback;
}

export function buildAttachmentUrl(
  consultationId: string,
  attachmentId: string,
): string {
  return `/api/v1/consultations/${encodeURIComponent(consultationId)}/attachments/${encodeURIComponent(attachmentId)}`;
}

export async function copyToClipboard(text: string): Promise<boolean> {
  try {
    if (
      typeof navigator === "undefined" ||
      !navigator.clipboard ||
      typeof navigator.clipboard.writeText !== "function"
    ) {
      return false;
    }
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

export function pluralizeRu(
  count: number,
  forms: readonly [string, string, string],
): string {
  const abs = Math.abs(count) % 100;
  const last = abs % 10;
  if (abs > 10 && abs < 20) {
    return forms[2];
  }
  if (last === 1) {
    return forms[0];
  }
  if (last >= 2 && last <= 4) {
    return forms[1];
  }
  return forms[2];
}

const POINTS_UNIT_RE = /^баллы(?:\s*\([^)]*\))?$/i;
const POINTS_UNIT_FORMS: readonly [string, string, string] = [
  "балл",
  "балла",
  "баллов",
];

export function formatMetricOptionLabel(title: string, unit: string): string {
  const cleanUnit = unit.trim();
  if (!cleanUnit) {
    return title;
  }
  if (POINTS_UNIT_RE.test(cleanUnit)) {
    return `${title} (баллы)`;
  }
  if (cleanUnit.includes("(") || cleanUnit.includes(")")) {
    return `${title}, ${cleanUnit}`;
  }
  return `${title} (${cleanUnit})`;
}

export function formatMetricValueWithUnit(
  value: number | string,
  unit: string,
): string {
  const cleanUnit = unit.trim();
  if (!cleanUnit) {
    return String(value);
  }
  if (POINTS_UNIT_RE.test(cleanUnit)) {
    const numeric = typeof value === "number" ? value : Number(value);
    if (Number.isFinite(numeric)) {
      const unitWord = Number.isInteger(numeric)
        ? pluralizeRu(numeric, POINTS_UNIT_FORMS)
        : POINTS_UNIT_FORMS[1];
      return `${value} ${unitWord}`;
    }
    return `${value} ${POINTS_UNIT_FORMS[2]}`;
  }
  return `${value} ${cleanUnit}`;
}

export function formatMetricRange(
  minValue: number,
  maxValue: number,
  unit: string,
): string {
  const cleanUnit = unit.trim();
  if (!cleanUnit) {
    return `${minValue}–${maxValue}`;
  }
  if (POINTS_UNIT_RE.test(cleanUnit)) {
    const unitWord = Number.isInteger(maxValue)
      ? pluralizeRu(maxValue, POINTS_UNIT_FORMS)
      : POINTS_UNIT_FORMS[1];
    return `${minValue}–${maxValue} ${unitWord}`;
  }
  return `${minValue}–${maxValue} ${cleanUnit}`;
}

const LLM_DISCLAIMER_PREFIX_RE =
  /^\s*Подготовлено ИИ(?:\s*\(черновик\))?\.\s*(?:\r?\n+|$)/;

export function stripLlmDisclaimerPrefix(content: string): string {
  if (!LLM_DISCLAIMER_PREFIX_RE.test(content)) {
    return content;
  }
  return content.replace(LLM_DISCLAIMER_PREFIX_RE, "").replace(/^\s+/, "");
}
