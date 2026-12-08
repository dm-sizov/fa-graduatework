import { PLAN_EDITOR_RU } from "../../i18n/planEditor";
import { RU } from "../../i18n/ru";
import {
  KEY_PATTERN,
  TIME_HHMM_PATTERN,
  parseFiniteFloatString,
  parseStrictIntegerString,
  splitCommaList,
} from "./slugAndRefs";
import type { PlanDraft, PlanValidationResult } from "./types";
import { validateCheckinDrafts } from "./validateCheckins";

export function validatePlanDraft(draft: PlanDraft): PlanValidationResult {
  const fieldErrors: Record<string, string> = {};
  const summarySet = new Set<string>();

  const addError = (fieldKey: string, message: string) => {
    if (!fieldErrors[fieldKey]) {
      fieldErrors[fieldKey] = message;
    }
    summarySet.add(message);
  };

  const trimmedNote = draft.changeNote.trim();
  if (trimmedNote.length === 0 || trimmedNote.length > 1000) {
    addError("changeNote", RU.planEditor.validationChangeNoteRequired);
  }

  if (draft.items.length === 0) {
    addError("items", RU.planEditor.validationItemsRequired);
  }

  const seenTitles = new Set<string>();

  draft.items.forEach((item, index) => {
    const prefix = `items.${index}`;
    const trimmedTitle = item.title.trim();
    if (trimmedTitle.length === 0 || trimmedTitle.length > 160) {
      addError(`${prefix}.title`, RU.planEditor.validationItemTitleRequired);
    } else {
      const normalizedTitle = trimmedTitle.toLowerCase();
      if (seenTitles.has(normalizedTitle)) {
        addError(`${prefix}.title`, RU.planEditor.validationItemTitleDuplicate);
      }
      seenTitles.add(normalizedTitle);
    }

    const trimmedInstructions = item.instructions.trim();
    if (trimmedInstructions.length === 0 || trimmedInstructions.length > 2000) {
      addError(
        `${prefix}.instructions`,
        RU.planEditor.validationItemInstructionsRequired,
      );
    }

    const windowMinutes = parseStrictIntegerString(item.windowMinutes);
    if (windowMinutes === null || windowMinutes < 15 || windowMinutes > 720) {
      addError(
        `${prefix}.windowMinutes`,
        RU.planEditor.validationWindowMinutes,
      );
    }

    if (item.scheduleMode === "times") {
      const times = splitCommaList(item.timesText);
      const uniqueTimes = new Set(times);
      const allValid =
        times.length > 0 &&
        uniqueTimes.size === times.length &&
        times.every((t) => TIME_HHMM_PATTERN.test(t));
      if (!allValid) {
        addError(`${prefix}.timesText`, RU.planEditor.validationTimesRequired);
      }
    } else {
      const intervalHours = parseStrictIntegerString(item.intervalHours);
      if (intervalHours === null || intervalHours < 1 || intervalHours > 24) {
        addError(
          `${prefix}.intervalHours`,
          RU.planEditor.validationIntervalHours,
        );
      }
      if (!TIME_HHMM_PATTERN.test(item.anchorTime.trim())) {
        addError(`${prefix}.anchorTime`, RU.planEditor.validationAnchorTime);
      }
    }

    const validDays = item.daysOfWeek.filter(
      (d) => Number.isInteger(d) && d >= 1 && d <= 7,
    );
    if (
      validDays.length === 0 ||
      new Set(validDays).size !== item.daysOfWeek.length
    ) {
      addError(`${prefix}.daysOfWeek`, RU.planEditor.validationDaysOfWeek);
    }

    if (item.durationDays.trim().length > 0) {
      const durationDays = parseStrictIntegerString(item.durationDays);
      if (durationDays === null || durationDays < 1 || durationDays > 365) {
        addError(
          `${prefix}.durationDays`,
          RU.planEditor.validationDurationDays,
        );
      }
    }

    const repeatCount = parseStrictIntegerString(item.repeatCount);
    if (repeatCount === null || repeatCount < 0 || repeatCount > 5) {
      addError(`${prefix}.repeatCount`, RU.planEditor.validationRepeatCount);
    }

    const repeatEveryMin = parseStrictIntegerString(item.repeatEveryMin);
    if (
      repeatEveryMin === null ||
      repeatEveryMin < 5 ||
      repeatEveryMin > 120 ||
      (windowMinutes !== null && repeatEveryMin >= windowMinutes)
    ) {
      addError(
        `${prefix}.repeatEveryMin`,
        RU.planEditor.validationRepeatEveryMin,
      );
    }

    const maxSnoozes = parseStrictIntegerString(item.maxSnoozes);
    if (maxSnoozes === null || maxSnoozes < 0 || maxSnoozes > 3) {
      addError(`${prefix}.maxSnoozes`, RU.planEditor.validationMaxSnoozes);
    }

    const snoozeMinutes = parseStrictIntegerString(item.snoozeMinutes);
    if (
      snoozeMinutes === null ||
      snoozeMinutes < 5 ||
      snoozeMinutes > 60 ||
      (windowMinutes !== null && snoozeMinutes >= windowMinutes)
    ) {
      addError(
        `${prefix}.snoozeMinutes`,
        RU.planEditor.validationSnoozeMinutes,
      );
    }

    const consecutiveMisses = parseStrictIntegerString(item.consecutiveMisses);
    if (
      consecutiveMisses === null ||
      consecutiveMisses < 2 ||
      consecutiveMisses > 10
    ) {
      addError(
        `${prefix}.consecutiveMisses`,
        RU.planEditor.validationConsecutiveMisses,
      );
    }

    const rateThreshold = parseFiniteFloatString(item.rateThreshold);
    if (
      rateThreshold === null ||
      rateThreshold < 0.1 ||
      rateThreshold > 0.95
    ) {
      addError(
        `${prefix}.rateThreshold`,
        RU.planEditor.validationRateThreshold,
      );
    }

    const rateWindowDays = parseStrictIntegerString(item.rateWindowDays);
    if (
      rateWindowDays === null ||
      rateWindowDays < 3 ||
      rateWindowDays > 30
    ) {
      addError(
        `${prefix}.rateWindowDays`,
        RU.planEditor.validationRateWindowDays,
      );
    }
  });

  const seenMetricKeys = new Set<string>();
  draft.metrics.forEach((metric, index) => {
    const prefix = `metrics.${index}`;
    const title = metric.title.trim();
    if (title.length === 0 || title.length > 120) {
      addError(`${prefix}.title`, RU.planEditor.validationMetricTitleRequired);
    }

    const key = metric.key.trim();
    if (!(metric.autoKey && key.length === 0 && title.length === 0)) {
      if (!KEY_PATTERN.test(key)) {
        addError(`${prefix}.key`, PLAN_EDITOR_RU.validation.keyAutoInvalid);
      } else if (seenMetricKeys.has(key)) {
        addError(`${prefix}.key`, PLAN_EDITOR_RU.validation.keyDuplicate);
      } else {
        seenMetricKeys.add(key);
      }
    }

    const unit = metric.unit.trim();
    if (unit.length === 0 || unit.length > 32) {
      addError(`${prefix}.unit`, RU.planEditor.validationMetricUnitRequired);
    }

    const minVal = parseFiniteFloatString(metric.minValue);
    const maxVal = parseFiniteFloatString(metric.maxValue);
    if (minVal === null || maxVal === null || minVal >= maxVal) {
      addError(`${prefix}.range`, RU.planEditor.validationMetricRange);
    }

    const trimmedTimes = metric.timesText.trim();
    if (trimmedTimes.length > 0) {
      const times = splitCommaList(trimmedTimes);
      const uniqueTimes = new Set(times);
      if (
        times.length === 0 ||
        uniqueTimes.size !== times.length ||
        !times.every((t) => TIME_HHMM_PATTERN.test(t))
      ) {
        addError(
          `${prefix}.timesText`,
          RU.planEditor.validationMetricTimesInvalid,
        );
      }
    }
  });

  const seenFaqKeys = new Set<string>();
  draft.faq.forEach((entry, index) => {
    const prefix = `faq.${index}`;
    const title = entry.title.trim();
    if (title.length === 0 || title.length > 160) {
      addError(`${prefix}.title`, RU.planEditor.validationFaqTitleRequired);
    }

    const key = entry.key.trim();
    if (!(entry.autoKey && key.length === 0 && title.length === 0)) {
      if (!KEY_PATTERN.test(key)) {
        addError(`${prefix}.key`, PLAN_EDITOR_RU.validation.keyAutoInvalid);
      } else if (seenFaqKeys.has(key)) {
        addError(`${prefix}.key`, PLAN_EDITOR_RU.validation.keyDuplicate);
      } else {
        seenFaqKeys.add(key);
      }
    }

    const keywords = splitCommaList(entry.keywordsText);
    if (keywords.length === 0 || keywords.some((kw) => kw.length > 120)) {
      addError(
        `${prefix}.keywordsText`,
        RU.planEditor.validationFaqKeywordsRequired,
      );
    }

    const answer = entry.answer.trim();
    if (answer.length === 0 || answer.length > 2000) {
      addError(`${prefix}.answer`, RU.planEditor.validationFaqAnswerRequired);
    }
  });

  validateCheckinDrafts(draft.checkins, addError);

  draft.redFlagKeywords.forEach((kw, index) => {
    const trimmed = kw.trim();
    if (trimmed.length === 0 || trimmed.length > 160) {
      addError(
        `redFlagKeywords.${index}`,
        PLAN_EDITOR_RU.validation.redFlagKeywordInvalid,
      );
    }
  });

  const seenCardKeys = new Set<string>();
  draft.educationalCards.forEach((card, index) => {
    const prefix = `educationalCards.${index}`;
    const title = card.title.trim();
    if (title.length === 0 || title.length > 160) {
      addError(
        `${prefix}.title`,
        PLAN_EDITOR_RU.validation.cardTitleRequired,
      );
    }

    const key = card.key.trim();
    if (!(card.autoKey && key.length === 0 && title.length === 0)) {
      if (!KEY_PATTERN.test(key)) {
        addError(`${prefix}.key`, PLAN_EDITOR_RU.validation.keyAutoInvalid);
      } else if (seenCardKeys.has(key)) {
        addError(`${prefix}.key`, PLAN_EDITOR_RU.validation.keyDuplicate);
      } else {
        seenCardKeys.add(key);
      }
    }

    const body = card.body.trim();
    if (body.length === 0 || body.length > 3000) {
      addError(`${prefix}.body`, PLAN_EDITOR_RU.validation.cardBodyRequired);
    }

    const keywords = splitCommaList(card.keywordsText);
    if (keywords.some((kw) => kw.length > 120)) {
      addError(
        `${prefix}.keywordsText`,
        PLAN_EDITOR_RU.validation.cardKeywordsInvalid,
      );
    }
  });

  const summaryErrors = Array.from(summarySet);
  return {
    isValid: summaryErrors.length === 0,
    summaryErrors,
    fieldErrors,
  };
}
