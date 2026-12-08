import { PLAN_EDITOR_RU } from "../../i18n/planEditor";
import {
  CHECKIN_SLUG_PATTERN,
  KEY_PATTERN,
  parseFiniteFloatString,
} from "./slugAndRefs";
import type { CheckinDraft } from "./types";

export function validateCheckinDrafts(
  checkins: CheckinDraft[],
  addError: (fieldKey: string, message: string) => void,
): void {
  const seenCheckinSlugs = new Set<string>();
  const seenQuestionIds = new Set<string>();
  checkins.forEach((checkin, checkinIndex) => {
    if (!checkin.enabled) {
      return;
    }

    const prefix = `checkins.${checkinIndex}`;
    const title = checkin.title.trim();
    if (title.length === 0 || title.length > 160) {
      addError(`${prefix}.title`, PLAN_EDITOR_RU.validation.checkinTitleRequired);
    }

    const slug = checkin.slug.trim();
    if (!(checkin.autoSlug && slug.length === 0 && title.length === 0)) {
      if (!CHECKIN_SLUG_PATTERN.test(slug)) {
        addError(`${prefix}.slug`, PLAN_EDITOR_RU.validation.keyAutoInvalid);
      } else if (seenCheckinSlugs.has(slug)) {
        addError(
          `${prefix}.slug`,
          PLAN_EDITOR_RU.validation.checkinSlugDuplicate,
        );
      } else {
        seenCheckinSlugs.add(slug);
      }
    }

    if (checkin.questions.length === 0) {
      addError(
        `${prefix}.questions`,
        PLAN_EDITOR_RU.validation.checkinQuestionsRequired,
      );
    }

    checkin.questions.forEach((question, questionIndex) => {
      const qPrefix = `${prefix}.questions.${questionIndex}`;
      const qText = question.text.trim();
      if (qText.length === 0 || qText.length > 500) {
        addError(
          `${qPrefix}.text`,
          PLAN_EDITOR_RU.validation.questionTextRequired,
        );
      }

      const qId = question.id.trim();
      if (!(question.autoId && qId.length === 0 && qText.length === 0)) {
        if (!KEY_PATTERN.test(qId)) {
          addError(`${qPrefix}.id`, PLAN_EDITOR_RU.validation.keyAutoInvalid);
        } else if (seenQuestionIds.has(qId)) {
          addError(
            `${qPrefix}.id`,
            PLAN_EDITOR_RU.validation.questionIdDuplicate,
          );
        } else {
          seenQuestionIds.add(qId);
        }
      }

      if (question.type === "scale") {
        const minVal = parseFiniteFloatString(question.min);
        const maxVal = parseFiniteFloatString(question.max);
        if (
          minVal === null ||
          maxVal === null ||
          !Number.isInteger(minVal) ||
          !Number.isInteger(maxVal) ||
          minVal >= maxVal ||
          question.options.length > 0
        ) {
          addError(
            `${qPrefix}.range`,
            PLAN_EDITOR_RU.validation.questionScaleBounds,
          );
        }
      } else if (question.type === "number") {
        const minVal = parseFiniteFloatString(question.min);
        const maxVal = parseFiniteFloatString(question.max);
        if (
          minVal === null ||
          maxVal === null ||
          minVal >= maxVal ||
          question.options.length > 0
        ) {
          addError(
            `${qPrefix}.range`,
            PLAN_EDITOR_RU.validation.questionNumberBounds,
          );
        }
      } else if (question.type === "choice") {
        if (question.options.length < 2) {
          addError(
            `${qPrefix}.options`,
            PLAN_EDITOR_RU.validation.questionChoiceOptionsMin,
          );
        }
        const seenValues = new Set<string>();
        question.options.forEach((opt, optIndex) => {
          const optPrefix = `${qPrefix}.options.${optIndex}`;
          const label = opt.label.trim();
          if (label.length === 0 || label.length > 160) {
            addError(
              `${optPrefix}.label`,
              PLAN_EDITOR_RU.validation.questionChoiceOptionLabel,
            );
          }

          const val = opt.value.trim();
          if (!(opt.autoValue && val.length === 0 && label.length === 0)) {
            if (val.length === 0 || val.length > 64) {
              addError(
                `${optPrefix}.value`,
                PLAN_EDITOR_RU.validation.keyAutoInvalid,
              );
            } else if (seenValues.has(val)) {
              addError(
                `${optPrefix}.value`,
                PLAN_EDITOR_RU.validation.questionChoiceOptionDuplicate,
              );
            } else {
              seenValues.add(val);
            }
          }
        });
      } else if (question.type === "text") {
        if (
          question.min.trim().length > 0 ||
          question.max.trim().length > 0 ||
          question.options.length > 0
        ) {
          addError(
            `${qPrefix}.type`,
            PLAN_EDITOR_RU.validation.questionTextNoBoundsOrOptions,
          );
        }
      } else if (question.type === "bool") {
        if (
          question.min.trim().length > 0 ||
          question.max.trim().length > 0 ||
          question.options.length > 0
        ) {
          addError(
            `${qPrefix}.type`,
            PLAN_EDITOR_RU.validation.questionBoolNoBoundsOrOptions,
          );
        }
      }
    });
  });
}
