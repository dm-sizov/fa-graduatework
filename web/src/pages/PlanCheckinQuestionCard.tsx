import { Plus, Trash2 } from "lucide-react";

import {
  Badge,
  Button,
  Input,
  Select,
  type SelectOption,
} from "../components/ui";
import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { RU } from "../i18n/ru";
import {
  type QuestionDraft,
  type QuestionType,
} from "../lib/planMapper";

const QUESTION_TYPE_OPTIONS: ReadonlyArray<SelectOption> = [
  { value: "bool", label: PLAN_EDITOR_RU.checkins.questionTypes.bool },
  { value: "scale", label: PLAN_EDITOR_RU.checkins.questionTypes.scale },
  { value: "choice", label: PLAN_EDITOR_RU.checkins.questionTypes.choice },
  { value: "number", label: PLAN_EDITOR_RU.checkins.questionTypes.number },
  { value: "text", label: PLAN_EDITOR_RU.checkins.questionTypes.text },
];

function isQuestionTypeValue(value: string): value is QuestionType {
  return (
    value === "bool" ||
    value === "scale" ||
    value === "choice" ||
    value === "number" ||
    value === "text"
  );
}

export interface PlanCheckinQuestionCardProps {
  checkinIndex: number;
  questionIndex: number;
  question: QuestionDraft;
  isReferenced: boolean;
  referencedOptions?: ReadonlySet<string>;
  fieldErrors: Record<string, string>;
  onRemoveQuestion: (checkinIndex: number, questionIndex: number) => void;
  onUpdateQuestionText: (
    checkinIndex: number,
    questionIndex: number,
    nextText: string,
    isReferenced: boolean,
  ) => void;
  onChangeQuestionType: (
    checkinIndex: number,
    questionIndex: number,
    nextType: QuestionType,
  ) => void;
  onToggleRequired: (
    checkinIndex: number,
    questionIndex: number,
    required: boolean,
  ) => void;
  onChangeBounds: (
    checkinIndex: number,
    questionIndex: number,
    patch: { min?: string; max?: string },
  ) => void;
  onAddOption: (checkinIndex: number, questionIndex: number) => void;
  onRemoveOption: (
    checkinIndex: number,
    questionIndex: number,
    optionIndex: number,
  ) => void;
  onUpdateOptionLabel: (
    checkinIndex: number,
    questionIndex: number,
    optionIndex: number,
    nextLabel: string,
    isOptionReferenced: boolean,
  ) => void;
}

export function PlanCheckinQuestionCard({
  checkinIndex,
  questionIndex,
  question,
  isReferenced,
  referencedOptions,
  fieldErrors,
  onRemoveQuestion,
  onUpdateQuestionText,
  onChangeQuestionType,
  onToggleRequired,
  onChangeBounds,
  onAddOption,
  onRemoveOption,
  onUpdateOptionLabel,
}: PlanCheckinQuestionCardProps) {
  const qPrefix = `checkins.${checkinIndex}.questions.${questionIndex}`;
  const idError = fieldErrors[`${qPrefix}.id`];
  const typeError = fieldErrors[`${qPrefix}.type`];
  const rangeError = fieldErrors[`${qPrefix}.range`];
  const optionsError = fieldErrors[`${qPrefix}.options`];

  return (
    <div className="space-y-3 rounded-md border border-border bg-surface p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs font-semibold text-ink tabular-nums">
            {PLAN_EDITOR_RU.checkins.questionNumberPrefix} № {questionIndex + 1}
          </span>
          {isReferenced ? (
            <Badge variant="accent">
              {PLAN_EDITOR_RU.referencedInRulesBadge}
            </Badge>
          ) : null}
        </div>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={isReferenced}
          title={
            isReferenced
              ? PLAN_EDITOR_RU.checkins.questionDeleteBlockedHint
              : undefined
          }
          onClick={() => onRemoveQuestion(checkinIndex, questionIndex)}
        >
          <Trash2 className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{RU.planEditor.removeItem}</span>
        </Button>
      </div>

      <div>
        <Input
          label={PLAN_EDITOR_RU.checkins.fieldQuestionText}
          value={question.text}
          maxLength={500}
          error={fieldErrors[`${qPrefix}.text`] ?? idError}
          onChange={(event) =>
            onUpdateQuestionText(
              checkinIndex,
              questionIndex,
              event.target.value,
              isReferenced,
            )
          }
        />
      </div>

      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:gap-4">
        <div className="w-full sm:w-72">
          <Select
            label={PLAN_EDITOR_RU.checkins.fieldQuestionType}
            options={QUESTION_TYPE_OPTIONS}
            value={question.type}
            disabled={isReferenced}
            error={typeError}
            onChange={(event) => {
              if (isQuestionTypeValue(event.target.value)) {
                onChangeQuestionType(
                  checkinIndex,
                  questionIndex,
                  event.target.value,
                );
              }
            }}
          />
        </div>
        <div className="sm:pt-[1.625rem]">
          <label className="inline-flex h-10 cursor-pointer items-center gap-2 whitespace-nowrap text-sm font-medium text-ink">
            <input
              type="checkbox"
              checked={question.required}
              onChange={(event) =>
                onToggleRequired(
                  checkinIndex,
                  questionIndex,
                  event.target.checked,
                )
              }
              className="h-4 w-4 shrink-0 rounded border-border-strong text-accent focus:ring-accent"
            />
            <span>{PLAN_EDITOR_RU.checkins.fieldRequired}</span>
          </label>
        </div>
      </div>

      {question.type === "scale" || question.type === "number" ? (
        <div className="grid grid-cols-2 gap-3 sm:max-w-sm">
          <Input
            type="number"
            step={question.type === "scale" ? "1" : "any"}
            label={PLAN_EDITOR_RU.checkins.fieldMin}
            value={question.min}
            error={rangeError}
            onChange={(event) =>
              onChangeBounds(checkinIndex, questionIndex, {
                min: event.target.value,
              })
            }
          />
          <Input
            type="number"
            step={question.type === "scale" ? "1" : "any"}
            label={PLAN_EDITOR_RU.checkins.fieldMax}
            value={question.max}
            onChange={(event) =>
              onChangeBounds(checkinIndex, questionIndex, {
                max: event.target.value,
              })
            }
          />
        </div>
      ) : null}

      {question.type === "choice" ? (
        <div className="space-y-2 rounded-md border border-border bg-canvas p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-medium text-ink-secondary">
              {PLAN_EDITOR_RU.checkins.optionsHeading}
            </span>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              onClick={() => onAddOption(checkinIndex, questionIndex)}
            >
              <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              <span>{PLAN_EDITOR_RU.checkins.addOptionButton}</span>
            </Button>
          </div>

          {optionsError ? (
            <p role="alert" className="text-xs text-clinical-urgent-text">
              {optionsError}
            </p>
          ) : null}

          <div className="space-y-2">
            {question.options.map((opt, optionIndex) => {
              const optPrefix = `${qPrefix}.options.${optionIndex}`;
              const isOptionReferenced = Boolean(
                opt.value.length > 0 && referencedOptions?.has(opt.value),
              );
              const optError =
                fieldErrors[`${optPrefix}.label`] ??
                fieldErrors[`${optPrefix}.value`];

              return (
                <div
                  key={opt.localId}
                  className="flex flex-col gap-2 sm:flex-row sm:items-start"
                >
                  <div className="flex-1">
                    <Input
                      aria-label={`${PLAN_EDITOR_RU.checkins.optionLabelPlaceholder} ${optionIndex + 1}`}
                      placeholder={
                        PLAN_EDITOR_RU.checkins.optionLabelPlaceholder
                      }
                      value={opt.label}
                      maxLength={160}
                      error={optError}
                      onChange={(event) =>
                        onUpdateOptionLabel(
                          checkinIndex,
                          questionIndex,
                          optionIndex,
                          event.target.value,
                          isOptionReferenced,
                        )
                      }
                    />
                  </div>
                  <div className="flex shrink-0 items-center gap-2 pt-1">
                    {isOptionReferenced ? (
                      <Badge variant="accent">
                        {PLAN_EDITOR_RU.checkins.optionReferencedBadge}
                      </Badge>
                    ) : null}
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={
                        isOptionReferenced || question.options.length <= 2
                      }
                      title={
                        isOptionReferenced
                          ? PLAN_EDITOR_RU.checkins.optionDeleteBlockedHint
                          : undefined
                      }
                      onClick={() =>
                        onRemoveOption(checkinIndex, questionIndex, optionIndex)
                      }
                    >
                      <Trash2
                        className="h-3.5 w-3.5 shrink-0"
                        aria-hidden="true"
                      />
                      <span>{RU.planEditor.removeItem}</span>
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}
    </div>
  );
}
