import { Plus, Trash2 } from "lucide-react";

import {
  Alert,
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
import type { EducationalCardDraft } from "../lib/planMapper";

export interface PlanSafetyAndCardsSectionProps {
  redFlagKeywords: ReadonlyArray<string>;
  educationalCards: ReadonlyArray<EducationalCardDraft>;
  fieldErrors: Record<string, string>;
  onAddRedFlagKeyword: () => void;
  onRemoveRedFlagKeyword: (index: number) => void;
  onUpdateRedFlagKeyword: (index: number, value: string) => void;
  onAddCard: () => void;
  onRemoveCard: (index: number) => void;
  onUpdateCard: (index: number, patch: Partial<EducationalCardDraft>) => void;
}

export function PlanSafetyAndCardsSection({
  redFlagKeywords,
  educationalCards,
  fieldErrors,
  onAddRedFlagKeyword,
  onRemoveRedFlagKeyword,
  onUpdateRedFlagKeyword,
  onAddCard,
  onRemoveCard,
  onUpdateCard,
}: PlanSafetyAndCardsSectionProps) {
  return (
    <>
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <CardTitle>{PLAN_EDITOR_RU.safety.redFlagsTitle}</CardTitle>
            <CardDescription>
              {PLAN_EDITOR_RU.safety.redFlagsDescription}
            </CardDescription>
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={onAddRedFlagKeyword}
            className="shrink-0"
          >
            <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{PLAN_EDITOR_RU.safety.addRedFlagButton}</span>
          </Button>
        </CardHeader>
        <CardContent className="space-y-3">
          <Alert variant="info">
            {PLAN_EDITOR_RU.safety.redFlagsSystemNotice}
          </Alert>

          {redFlagKeywords.length === 0 ? (
            <p className="text-sm text-ink-muted">
              {PLAN_EDITOR_RU.safety.redFlagsEmpty}
            </p>
          ) : (
            <div className="space-y-2">
              {redFlagKeywords.map((keyword, index) => (
                <div
                  key={`rfk-${index}`}
                  className="flex flex-col gap-2 sm:flex-row sm:items-start"
                >
                  <div className="flex-1">
                    <Input
                      aria-label={`${PLAN_EDITOR_RU.safety.redFlagsTitle} ${index + 1}`}
                      placeholder={PLAN_EDITOR_RU.safety.redFlagPlaceholder}
                      value={keyword}
                      maxLength={160}
                      error={fieldErrors[`redFlagKeywords.${index}`]}
                      onChange={(event) =>
                        onUpdateRedFlagKeyword(index, event.target.value)
                      }
                    />
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => onRemoveRedFlagKeyword(index)}
                    className="shrink-0 sm:mt-1"
                  >
                    <Trash2
                      className="h-3.5 w-3.5 shrink-0"
                      aria-hidden="true"
                    />
                    <span>{RU.planEditor.removeItem}</span>
                  </Button>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <CardTitle>{PLAN_EDITOR_RU.safety.cardsTitle}</CardTitle>
            <CardDescription>
              {PLAN_EDITOR_RU.safety.cardsDescription}
            </CardDescription>
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={onAddCard}
            className="shrink-0"
          >
            <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{PLAN_EDITOR_RU.safety.addCardButton}</span>
          </Button>
        </CardHeader>
        <CardContent className="space-y-4">
          {educationalCards.length === 0 ? (
            <p className="text-sm text-ink-muted">
              {PLAN_EDITOR_RU.safety.cardsEmpty}
            </p>
          ) : (
            educationalCards.map((card, index) => {
              const prefix = `educationalCards.${index}`;
              const bodyError = fieldErrors[`${prefix}.body`];
              const keyError = fieldErrors[`${prefix}.key`];

              return (
                <div
                  key={card.localId}
                  className="space-y-3 rounded-md border border-border bg-canvas p-4"
                >
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-ink tabular-nums">
                      {PLAN_EDITOR_RU.safety.cardNumberPrefix} № {index + 1}
                    </h3>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => onRemoveCard(index)}
                    >
                      <Trash2
                        className="h-3.5 w-3.5 shrink-0"
                        aria-hidden="true"
                      />
                      <span>{RU.planEditor.removeItem}</span>
                    </Button>
                  </div>

                  <div className="grid grid-cols-1 items-end gap-3 md:grid-cols-12">
                    <div className="md:col-span-6">
                      <Input
                        label={PLAN_EDITOR_RU.safety.fieldCardTitle}
                        value={card.title}
                        maxLength={160}
                        error={fieldErrors[`${prefix}.title`] ?? keyError}
                        onChange={(event) =>
                          onUpdateCard(index, { title: event.target.value })
                        }
                      />
                    </div>
                    <div className="md:col-span-6">
                      <Input
                        label={PLAN_EDITOR_RU.safety.fieldCardKeywords}
                        value={card.keywordsText}
                        error={fieldErrors[`${prefix}.keywordsText`]}
                        onChange={(event) =>
                          onUpdateCard(index, {
                            keywordsText: event.target.value,
                          })
                        }
                      />
                    </div>
                  </div>

                  <div>
                    <label
                      htmlFor={`${card.localId}-body`}
                      className="mb-1.5 block text-sm font-medium text-ink"
                    >
                      {PLAN_EDITOR_RU.safety.fieldCardBody}
                    </label>
                    <textarea
                      id={`${card.localId}-body`}
                      rows={3}
                      maxLength={3000}
                      value={card.body}
                      onChange={(event) =>
                        onUpdateCard(index, { body: event.target.value })
                      }
                      className={`block w-full rounded-md border bg-surface px-3 py-2 text-sm text-ink focus:outline-none focus:ring-2 ${
                        bodyError
                          ? "border-clinical-urgent-border focus:border-clinical-urgent-text focus:ring-clinical-urgent-border/40"
                          : "border-border-strong focus:border-accent focus:ring-accent/20"
                      }`}
                    />
                    {bodyError ? (
                      <p
                        role="alert"
                        className="mt-1 text-xs text-clinical-urgent-text"
                      >
                        {bodyError}
                      </p>
                    ) : null}
                  </div>
                </div>
              );
            })
          )}
        </CardContent>
      </Card>
    </>
  );
}
