import { Plus, Trash2 } from "lucide-react";

import {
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
import type { FaqDraft, MetricDraft } from "../lib/planMapper";

export interface PlanMetricsAndFaqSectionProps {
  metrics: ReadonlyArray<MetricDraft>;
  faq: ReadonlyArray<FaqDraft>;
  referencedMetricKeys: ReadonlySet<string>;
  fieldErrors: Record<string, string>;
  onAddMetric: () => void;
  onRemoveMetric: (index: number) => void;
  onUpdateMetric: (index: number, patch: Partial<MetricDraft>) => void;
  onAddFaq: () => void;
  onRemoveFaq: (index: number) => void;
  onUpdateFaq: (index: number, patch: Partial<FaqDraft>) => void;
}

export function PlanMetricsAndFaqSection({
  metrics,
  faq,
  referencedMetricKeys,
  fieldErrors,
  onAddMetric,
  onRemoveMetric,
  onUpdateMetric,
  onAddFaq,
  onRemoveFaq,
  onUpdateFaq,
}: PlanMetricsAndFaqSectionProps) {
  return (
    <>
      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <CardTitle>{RU.planEditor.metricsTitle}</CardTitle>
            <CardDescription>
              {RU.planEditor.metricsDescription}
            </CardDescription>
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={onAddMetric}
            className="shrink-0"
          >
            <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{RU.planEditor.addMetric}</span>
          </Button>
        </CardHeader>
        <CardContent className="space-y-4">
          {metrics.length === 0 ? (
            <p className="text-sm text-ink-muted">{RU.planEditor.metricsEmpty}</p>
          ) : (
            metrics.map((metric, index) => {
              const prefix = `metrics.${index}`;
              const isReferenced =
                metric.key.length > 0 && referencedMetricKeys.has(metric.key);
              const keyError = fieldErrors[`${prefix}.key`];
              return (
                <div
                  key={metric.localId}
                  className="space-y-3 rounded-md border border-border bg-canvas p-4"
                >
                  {isReferenced ? (
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge variant="accent">
                        {PLAN_EDITOR_RU.referencedInRulesBadge}
                      </Badge>
                    </div>
                  ) : null}

                  <div className="grid grid-cols-1 items-end gap-3 md:grid-cols-12">
                    <div className="md:col-span-5">
                      <Input
                        label={RU.planEditor.fieldMetricTitle}
                        value={metric.title}
                        maxLength={120}
                        error={fieldErrors[`${prefix}.title`] ?? keyError}
                        onChange={(event) =>
                          onUpdateMetric(index, { title: event.target.value })
                        }
                      />
                    </div>
                    <div className="md:col-span-3">
                      <Input
                        label={RU.planEditor.fieldMetricUnit}
                        value={metric.unit}
                        maxLength={32}
                        error={fieldErrors[`${prefix}.unit`]}
                        onChange={(event) =>
                          onUpdateMetric(index, { unit: event.target.value })
                        }
                      />
                    </div>
                    <div className="md:col-span-4">
                      <Input
                        label={RU.planEditor.fieldMetricTimes}
                        placeholder="09:00, 21:00"
                        value={metric.timesText}
                        error={fieldErrors[`${prefix}.timesText`]}
                        onChange={(event) =>
                          onUpdateMetric(index, {
                            timesText: event.target.value,
                            scheduleIntervalHours: null,
                            scheduleAnchorTime: null,
                          })
                        }
                      />
                    </div>
                  </div>

                  <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
                    <div className="grid flex-1 grid-cols-2 items-end gap-3">
                      <Input
                        type="number"
                        step="any"
                        label={RU.planEditor.fieldMetricMin}
                        value={metric.minValue}
                        error={fieldErrors[`${prefix}.range`]}
                        onChange={(event) =>
                          onUpdateMetric(index, {
                            minValue: event.target.value,
                          })
                        }
                      />
                      <Input
                        type="number"
                        step="any"
                        label={RU.planEditor.fieldMetricMax}
                        value={metric.maxValue}
                        onChange={(event) =>
                          onUpdateMetric(index, {
                            maxValue: event.target.value,
                          })
                        }
                      />
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={isReferenced}
                      title={
                        isReferenced
                          ? PLAN_EDITOR_RU.referencedMetricDeleteHint
                          : undefined
                      }
                      onClick={() => onRemoveMetric(index)}
                      className="shrink-0 sm:mb-1"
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
            })
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0">
            <CardTitle>{RU.planEditor.faqTitle}</CardTitle>
            <CardDescription>{RU.planEditor.faqDescription}</CardDescription>
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            onClick={onAddFaq}
            className="shrink-0"
          >
            <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{RU.planEditor.addFaq}</span>
          </Button>
        </CardHeader>
        <CardContent className="space-y-4">
          {faq.length === 0 ? (
            <p className="text-sm text-ink-muted">{RU.planEditor.faqEmpty}</p>
          ) : (
            faq.map((entry, index) => {
              const prefix = `faq.${index}`;
              const answerError = fieldErrors[`${prefix}.answer`];
              const keyError = fieldErrors[`${prefix}.key`];
              return (
                <div
                  key={entry.localId}
                  className="space-y-3 rounded-md border border-border bg-canvas p-4"
                >
                  <div className="grid grid-cols-1 items-end gap-3 md:grid-cols-12">
                    <div className="md:col-span-7">
                      <Input
                        label={RU.planEditor.fieldFaqTitle}
                        value={entry.title}
                        maxLength={160}
                        error={fieldErrors[`${prefix}.title`] ?? keyError}
                        onChange={(event) =>
                          onUpdateFaq(index, { title: event.target.value })
                        }
                      />
                    </div>
                    <div className="md:col-span-5">
                      <Input
                        label={RU.planEditor.fieldFaqKeywords}
                        value={entry.keywordsText}
                        error={fieldErrors[`${prefix}.keywordsText`]}
                        onChange={(event) =>
                          onUpdateFaq(index, {
                            keywordsText: event.target.value,
                          })
                        }
                      />
                    </div>
                  </div>

                  <div>
                    <label
                      htmlFor={`${entry.localId}-answer`}
                      className="mb-1.5 block text-sm font-medium text-ink"
                    >
                      {RU.planEditor.fieldFaqAnswer}
                    </label>
                    <textarea
                      id={`${entry.localId}-answer`}
                      rows={2}
                      maxLength={2000}
                      value={entry.answer}
                      onChange={(event) =>
                        onUpdateFaq(index, { answer: event.target.value })
                      }
                      className={`block w-full rounded-md border bg-surface px-3 py-2 text-sm text-ink focus:outline-none focus:ring-2 ${
                        answerError
                          ? "border-clinical-urgent-border focus:border-clinical-urgent-text focus:ring-clinical-urgent-border/40"
                          : "border-border-strong focus:border-accent focus:ring-accent/20"
                      }`}
                    />
                    {answerError ? (
                      <p
                        role="alert"
                        className="mt-1 text-xs text-clinical-urgent-text"
                      >
                        {answerError}
                      </p>
                    ) : null}
                  </div>

                  <div className="flex justify-end">
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => onRemoveFaq(index)}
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
            })
          )}
        </CardContent>
      </Card>
    </>
  );
}
