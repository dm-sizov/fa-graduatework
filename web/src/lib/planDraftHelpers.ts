import type { SelectOption } from "../components/ui";
import type { ProtocolTemplateSummary } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  createDefaultPlanItemDraft,
  createEmptyCheckinDraft,
  createEmptyEducationalCardDraft,
  createEmptyFaqDraft,
  createEmptyMetricDraft,
  duplicatePlanItemDraft,
  slugifyRuToKey,
  type CheckinDraft,
  type EducationalCardDraft,
  type FaqDraft,
  type MetricDraft,
  type PlanDraft,
  type PlanItemDraft,
} from "./planMapper";

export function buildTemplateSelectOptions(
  protocols: ReadonlyArray<ProtocolTemplateSummary> | undefined,
): SelectOption[] {
  return [
    { value: "", label: RU.planEditor.templateSelectPlaceholder },
    ...(protocols ?? []).map((protocol) => ({
      value: protocol.id,
      label: `${protocol.title} (v${protocol.version})`,
    })),
  ];
}

export function formatSavedPlanNotice(
  versionNumber: number,
  cancelledOccurrences: number,
): string {
  const cancelledSuffix =
    cancelledOccurrences > 0
      ? ` ${RU.planEditor.savedCancelledSuffix} ${cancelledOccurrences}.`
      : "";
  return `${RU.planEditor.savedVersionPrefix}${versionNumber}.${cancelledSuffix}`;
}

export function addPlanItemToDraft(prev: PlanDraft): PlanDraft {
  return { ...prev, items: [...prev.items, createDefaultPlanItemDraft()] };
}

export function removePlanItemFromDraft(
  prev: PlanDraft,
  index: number,
): PlanDraft {
  if (prev.items.length <= 1) {
    return prev;
  }
  return { ...prev, items: prev.items.filter((_, idx) => idx !== index) };
}

export function updatePlanItemInDraft(
  prev: PlanDraft,
  index: number,
  patch: Partial<PlanItemDraft>,
): PlanDraft {
  return {
    ...prev,
    items: prev.items.map((item, idx) =>
      idx === index ? { ...item, ...patch } : item,
    ),
  };
}

export function duplicatePlanItemInDraft(
  prev: PlanDraft,
  index: number,
): PlanDraft {
  const target = prev.items[index];
  if (!target) {
    return prev;
  }
  const nextItems = [...prev.items];
  nextItems.splice(index + 1, 0, duplicatePlanItemDraft(target));
  return { ...prev, items: nextItems };
}

export function addMetricToDraft(prev: PlanDraft): PlanDraft {
  return { ...prev, metrics: [...prev.metrics, createEmptyMetricDraft()] };
}

export function removeMetricFromDraft(
  prev: PlanDraft,
  index: number,
): PlanDraft {
  return { ...prev, metrics: prev.metrics.filter((_, idx) => idx !== index) };
}

export function updateMetricInDraft(
  prev: PlanDraft,
  index: number,
  patch: Partial<MetricDraft>,
): PlanDraft {
  const existingKeys = new Set(
    prev.metrics
      .filter((_, idx) => idx !== index)
      .map((m) => m.key)
      .filter((key) => key.length > 0),
  );
  return {
    ...prev,
    metrics: prev.metrics.map((metric, idx) => {
      if (idx !== index) {
        return metric;
      }
      const nextMetric: MetricDraft =
        "timesText" in patch
          ? {
              ...metric,
              scheduleIntervalHours: null,
              scheduleAnchorTime: null,
              ...patch,
            }
          : { ...metric, ...patch };
      if ("title" in patch && metric.autoKey && patch.key === undefined) {
        const nextTitle = patch.title ?? "";
        nextMetric.key =
          nextTitle.trim().length > 0
            ? slugifyRuToKey(nextTitle, existingKeys, "metric")
            : "";
      }
      return nextMetric;
    }),
  };
}

export function addFaqToDraft(prev: PlanDraft): PlanDraft {
  return { ...prev, faq: [...prev.faq, createEmptyFaqDraft()] };
}

export function removeFaqFromDraft(prev: PlanDraft, index: number): PlanDraft {
  return { ...prev, faq: prev.faq.filter((_, idx) => idx !== index) };
}

export function updateFaqInDraft(
  prev: PlanDraft,
  index: number,
  patch: Partial<FaqDraft>,
): PlanDraft {
  const existingKeys = new Set(
    prev.faq
      .filter((_, idx) => idx !== index)
      .map((entry) => entry.key)
      .filter((key) => key.length > 0),
  );
  return {
    ...prev,
    faq: prev.faq.map((entry, idx) => {
      if (idx !== index) {
        return entry;
      }
      const nextEntry: FaqDraft = { ...entry, ...patch };
      if ("title" in patch && entry.autoKey && patch.key === undefined) {
        const nextTitle = patch.title ?? "";
        nextEntry.key =
          nextTitle.trim().length > 0
            ? slugifyRuToKey(nextTitle, existingKeys, "faq")
            : "";
      }
      return nextEntry;
    }),
  };
}

export function addCheckinToDraft(prev: PlanDraft): PlanDraft {
  return { ...prev, checkins: [...prev.checkins, createEmptyCheckinDraft()] };
}

export function removeCheckinFromDraft(
  prev: PlanDraft,
  index: number,
): PlanDraft {
  return {
    ...prev,
    checkins: prev.checkins.filter((_, idx) => idx !== index),
  };
}

export function updateCheckinInDraft(
  prev: PlanDraft,
  index: number,
  patch: Partial<CheckinDraft>,
): PlanDraft {
  const existingSlugs = new Set(
    prev.checkins
      .filter((_, idx) => idx !== index)
      .map((entry) => entry.slug)
      .filter((slug) => slug.length > 0),
  );
  return {
    ...prev,
    checkins: prev.checkins.map((checkin, idx) => {
      if (idx !== index) {
        return checkin;
      }
      const nextCheckin: CheckinDraft =
        "scheduleTimes" in patch
          ? {
              ...checkin,
              scheduleIntervalHours: null,
              scheduleAnchorTime: null,
              ...patch,
            }
          : { ...checkin, ...patch };
      if ("title" in patch && checkin.autoSlug && patch.slug === undefined) {
        const nextTitle = patch.title ?? "";
        nextCheckin.slug =
          nextTitle.trim().length > 0
            ? slugifyRuToKey(nextTitle, existingSlugs, "survey")
            : "";
      }
      return nextCheckin;
    }),
  };
}

export function addRedFlagKeywordToDraft(prev: PlanDraft): PlanDraft {
  return { ...prev, redFlagKeywords: [...prev.redFlagKeywords, ""] };
}

export function removeRedFlagKeywordFromDraft(
  prev: PlanDraft,
  index: number,
): PlanDraft {
  return {
    ...prev,
    redFlagKeywords: prev.redFlagKeywords.filter((_, idx) => idx !== index),
  };
}

export function updateRedFlagKeywordInDraft(
  prev: PlanDraft,
  index: number,
  value: string,
): PlanDraft {
  return {
    ...prev,
    redFlagKeywords: prev.redFlagKeywords.map((kw, idx) =>
      idx === index ? value : kw,
    ),
  };
}

export function addCardToDraft(prev: PlanDraft): PlanDraft {
  return {
    ...prev,
    educationalCards: [
      ...prev.educationalCards,
      createEmptyEducationalCardDraft(),
    ],
  };
}

export function removeCardFromDraft(prev: PlanDraft, index: number): PlanDraft {
  return {
    ...prev,
    educationalCards: prev.educationalCards.filter((_, idx) => idx !== index),
  };
}

export function updateCardInDraft(
  prev: PlanDraft,
  index: number,
  patch: Partial<EducationalCardDraft>,
): PlanDraft {
  const existingKeys = new Set(
    prev.educationalCards
      .filter((_, idx) => idx !== index)
      .map((entry) => entry.key)
      .filter((key) => key.length > 0),
  );
  return {
    ...prev,
    educationalCards: prev.educationalCards.map((card, idx) => {
      if (idx !== index) {
        return card;
      }
      const nextCard: EducationalCardDraft = { ...card, ...patch };
      if ("title" in patch && card.autoKey && patch.key === undefined) {
        const nextTitle = patch.title ?? "";
        nextCard.key =
          nextTitle.trim().length > 0
            ? slugifyRuToKey(nextTitle, existingKeys, "card")
            : "";
      }
      return nextCard;
    }),
  };
}
