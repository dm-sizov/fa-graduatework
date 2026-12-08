import { Plus, Trash2 } from "lucide-react";

import {
  Alert,
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Input,
} from "../components/ui";
import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { RU } from "../i18n/ru";
import {
  createEmptyQuestionDraft,
  createEmptyQuestionOptionDraft,
  slugifyRuToKey,
  type CheckinDraft,
  type QuestionDraft,
  type QuestionOptionDraft,
  type QuestionType,
  type ReferencedKeysResult,
} from "../lib/planMapper";
import { PlanCheckinQuestionCard } from "./PlanCheckinQuestionCard";

export interface PlanCheckinsSectionProps {
  checkins: ReadonlyArray<CheckinDraft>;
  referencedKeys: ReferencedKeysResult;
  fieldErrors: Record<string, string>;
  onAddCheckin: () => void;
  onRemoveCheckin: (index: number) => void;
  onUpdateCheckin: (index: number, patch: Partial<CheckinDraft>) => void;
}

export function PlanCheckinsSection({
  checkins,
  referencedKeys,
  fieldErrors,
  onAddCheckin,
  onRemoveCheckin,
  onUpdateCheckin,
}: PlanCheckinsSectionProps) {
  const handleAddQuestion = (checkinIndex: number) => {
    const current = checkins[checkinIndex];
    if (!current) {
      return;
    }
    onUpdateCheckin(checkinIndex, {
      questions: [...current.questions, createEmptyQuestionDraft("bool")],
    });
  };

  const handleRemoveQuestion = (
    checkinIndex: number,
    questionIndex: number,
  ) => {
    const current = checkins[checkinIndex];
    if (!current) {
      return;
    }
    onUpdateCheckin(checkinIndex, {
      questions: current.questions.filter((_, idx) => idx !== questionIndex),
    });
  };

  const updateQuestion = (
    checkinIndex: number,
    questionIndex: number,
    updater: (
      question: QuestionDraft,
      siblingIds: Set<string>,
    ) => QuestionDraft,
  ) => {
    const current = checkins[checkinIndex];
    if (!current) {
      return;
    }
    const siblingIds = new Set<string>();
    checkins.forEach((checkin, cIdx) => {
      checkin.questions.forEach((q, qIdx) => {
        if (cIdx === checkinIndex && qIdx === questionIndex) {
          return;
        }
        if (q.id.length > 0) {
          siblingIds.add(q.id);
        }
      });
    });
    onUpdateCheckin(checkinIndex, {
      questions: current.questions.map((q, idx) =>
        idx === questionIndex ? updater(q, siblingIds) : q,
      ),
    });
  };

  const handleQuestionTypeChange = (
    checkinIndex: number,
    questionIndex: number,
    nextType: QuestionType,
  ) => {
    updateQuestion(checkinIndex, questionIndex, (q) => {
      if (nextType === "scale") {
        return {
          ...q,
          type: "scale",
          min: q.type === "scale" || q.type === "number" ? q.min || "1" : "1",
          max:
            q.type === "scale" || q.type === "number" ? q.max || "10" : "10",
          options: [],
        };
      }
      if (nextType === "number") {
        return {
          ...q,
          type: "number",
          min: q.type === "scale" || q.type === "number" ? q.min || "0" : "0",
          max:
            q.type === "scale" || q.type === "number" ? q.max || "100" : "100",
          options: [],
        };
      }
      if (nextType === "choice") {
        return {
          ...q,
          type: "choice",
          min: "",
          max: "",
          options:
            q.options.length >= 2
              ? q.options
              : [
                  createEmptyQuestionOptionDraft(),
                  createEmptyQuestionOptionDraft(),
                ],
        };
      }
      return {
        ...q,
        type: nextType,
        min: "",
        max: "",
        options: [],
      };
    });
  };

  const handleAddOption = (checkinIndex: number, questionIndex: number) => {
    updateQuestion(checkinIndex, questionIndex, (q) => ({
      ...q,
      options: [...q.options, createEmptyQuestionOptionDraft()],
    }));
  };

  const handleRemoveOption = (
    checkinIndex: number,
    questionIndex: number,
    optionIndex: number,
  ) => {
    updateQuestion(checkinIndex, questionIndex, (q) => ({
      ...q,
      options: q.options.filter((_, idx) => idx !== optionIndex),
    }));
  };

  const handleUpdateOptionLabel = (
    checkinIndex: number,
    questionIndex: number,
    optionIndex: number,
    nextLabel: string,
    isOptionReferenced: boolean,
  ) => {
    updateQuestion(checkinIndex, questionIndex, (q) => {
      const siblingValues = new Set(
        q.options
          .filter((_, idx) => idx !== optionIndex)
          .map((opt) => opt.value)
          .filter((val) => val.length > 0),
      );
      return {
        ...q,
        options: q.options.map((opt, idx): QuestionOptionDraft => {
          if (idx !== optionIndex) {
            return opt;
          }
          if (opt.autoValue && !isOptionReferenced) {
            return {
              ...opt,
              label: nextLabel,
              value:
                nextLabel.trim().length > 0
                  ? slugifyRuToKey(nextLabel, siblingValues, "option")
                  : "",
            };
          }
          return {
            ...opt,
            label: nextLabel,
          };
        }),
      };
    });
  };

  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <CardTitle>{PLAN_EDITOR_RU.checkins.title}</CardTitle>
          <CardDescription>
            {PLAN_EDITOR_RU.checkins.description}
          </CardDescription>
        </div>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          onClick={onAddCheckin}
          className="shrink-0"
        >
          <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{PLAN_EDITOR_RU.checkins.addButton}</span>
        </Button>
      </CardHeader>

      <CardContent className="space-y-5">
        {checkins.length === 0 ? (
          <p className="text-sm text-ink-muted">
            {PLAN_EDITOR_RU.checkins.empty}
          </p>
        ) : (
          checkins.map((checkin, checkinIndex) => {
            const prefix = `checkins.${checkinIndex}`;
            const hasReferencedQuestion = checkin.questions.some(
              (q) => q.id.length > 0 && referencedKeys.answerKeys.has(q.id),
            );
            const questionsError = fieldErrors[`${prefix}.questions`];
            const slugError = fieldErrors[`${prefix}.slug`];

            return (
              <div
                key={checkin.localId}
                className={`space-y-4 rounded-md border border-border p-4 ${
                  checkin.enabled ? "bg-canvas" : "bg-surface-subtle/60"
                }`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-semibold text-ink tabular-nums">
                      {PLAN_EDITOR_RU.checkins.surveyNumberPrefix} №{" "}
                      {checkinIndex + 1}
                    </h3>
                    {hasReferencedQuestion ? (
                      <Badge variant="accent">
                        {PLAN_EDITOR_RU.referencedInRulesBadge}
                      </Badge>
                    ) : null}
                    {!checkin.enabled ? (
                      <Badge variant="neutral">
                        {PLAN_EDITOR_RU.checkins.disabledBadge}
                      </Badge>
                    ) : null}
                  </div>

                  <div className="flex flex-wrap items-center gap-3">
                    <label className="inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-ink">
                      <input
                        type="checkbox"
                        role="switch"
                        aria-checked={checkin.enabled}
                        checked={checkin.enabled}
                        disabled={hasReferencedQuestion}
                        title={
                          hasReferencedQuestion
                            ? PLAN_EDITOR_RU.checkins.deleteBlockedHint
                            : undefined
                        }
                        onChange={(event) =>
                          onUpdateCheckin(checkinIndex, {
                            enabled: event.target.checked,
                          })
                        }
                        className="h-4 w-4 rounded border-border-strong text-accent focus:ring-accent disabled:cursor-not-allowed disabled:opacity-50"
                      />
                      <span>{PLAN_EDITOR_RU.checkins.enabledLabel}</span>
                    </label>

                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={hasReferencedQuestion}
                      title={
                        hasReferencedQuestion
                          ? PLAN_EDITOR_RU.checkins.deleteBlockedHint
                          : undefined
                      }
                      onClick={() => onRemoveCheckin(checkinIndex)}
                    >
                      <Trash2
                        className="h-3.5 w-3.5 shrink-0"
                        aria-hidden="true"
                      />
                      <span>{RU.planEditor.removeItem}</span>
                    </Button>
                  </div>
                </div>

                {!checkin.enabled ? (
                  <Alert variant="info">
                    {PLAN_EDITOR_RU.checkins.disabledNotice}
                  </Alert>
                ) : null}

                <div className="space-y-1.5">
                  <Input
                    label={PLAN_EDITOR_RU.checkins.fieldTitle}
                    placeholder={
                      PLAN_EDITOR_RU.checkins.fieldTitlePlaceholder
                    }
                    value={checkin.title}
                    maxLength={160}
                    error={fieldErrors[`${prefix}.title`] ?? slugError}
                    onChange={(event) =>
                      onUpdateCheckin(checkinIndex, {
                        title: event.target.value,
                      })
                    }
                  />
                  <p className="text-xs text-ink-secondary">
                    {PLAN_EDITOR_RU.checkins.manualRunHint}
                  </p>
                </div>

                <div className="space-y-3 border-t border-border pt-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs font-semibold uppercase tracking-wide text-ink-secondary">
                      {PLAN_EDITOR_RU.checkins.questionsHeading}
                    </p>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => handleAddQuestion(checkinIndex)}
                    >
                      <Plus
                        className="h-3.5 w-3.5 shrink-0"
                        aria-hidden="true"
                      />
                      <span>{PLAN_EDITOR_RU.checkins.addQuestionButton}</span>
                    </Button>
                  </div>

                  {questionsError ? (
                    <p
                      role="alert"
                      className="text-xs text-clinical-urgent-text"
                    >
                      {questionsError}
                    </p>
                  ) : null}

                  {checkin.questions.length === 0 ? (
                    <p className="text-sm text-ink-muted">
                      {PLAN_EDITOR_RU.checkins.questionsEmpty}
                    </p>
                  ) : (
                    checkin.questions.map((question, questionIndex) => (
                      <PlanCheckinQuestionCard
                        key={question.localId}
                        checkinIndex={checkinIndex}
                        questionIndex={questionIndex}
                        question={question}
                        isReferenced={
                          question.id.length > 0 &&
                          referencedKeys.answerKeys.has(question.id)
                        }
                        referencedOptions={referencedKeys.answerOptionValues.get(
                          question.id,
                        )}
                        fieldErrors={fieldErrors}
                        onRemoveQuestion={handleRemoveQuestion}
                        onUpdateQuestionText={(
                          cIdx,
                          qIdx,
                          nextText,
                          isReferenced,
                        ) =>
                          updateQuestion(cIdx, qIdx, (q, siblingIds) => ({
                            ...q,
                            text: nextText,
                            id:
                              q.autoId && !isReferenced
                                ? nextText.trim().length > 0
                                  ? slugifyRuToKey(
                                      nextText,
                                      siblingIds,
                                      "question",
                                    )
                                  : ""
                                : q.id,
                          }))
                        }
                        onChangeQuestionType={handleQuestionTypeChange}
                        onToggleRequired={(cIdx, qIdx, required) =>
                          updateQuestion(cIdx, qIdx, (q) => ({
                            ...q,
                            required,
                          }))
                        }
                        onChangeBounds={(cIdx, qIdx, patch) =>
                          updateQuestion(cIdx, qIdx, (q) => ({ ...q, ...patch }))
                        }
                        onAddOption={handleAddOption}
                        onRemoveOption={handleRemoveOption}
                        onUpdateOptionLabel={handleUpdateOptionLabel}
                      />
                    ))
                  )}
                </div>
              </div>
            );
          })
        )}
      </CardContent>
    </Card>
  );
}
