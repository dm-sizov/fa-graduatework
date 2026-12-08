import { useState } from "react";
import { ChevronDown, ChevronUp, Copy, Plus, Trash2 } from "lucide-react";

import {
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Input,
  Select,
  type SelectOption,
} from "../components/ui";
import type { PlanItemKind } from "../hooks/usePatients";
import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { RU } from "../i18n/ru";
import type { PlanItemDraft, ScheduleMode } from "../lib/planMapper";

export interface PlanItemsSectionProps {
  items: ReadonlyArray<PlanItemDraft>;
  fieldErrors: Record<string, string>;
  onAddItem: () => void;
  onRemoveItem: (index: number) => void;
  onDuplicateItem: (index: number) => void;
  onUpdateItem: (index: number, patch: Partial<PlanItemDraft>) => void;
}

const ITEM_KIND_OPTIONS: ReadonlyArray<SelectOption> = [
  { value: "medication", label: RU.planItemKind.medication },
  { value: "procedure", label: RU.planItemKind.procedure },
  { value: "measurement", label: RU.planItemKind.measurement },
  { value: "activity", label: RU.planItemKind.activity },
];

const SCHEDULE_MODE_OPTIONS: ReadonlyArray<SelectOption> = [
  { value: "times", label: RU.planEditor.scheduleModeTimes },
  { value: "interval", label: RU.planEditor.scheduleModeInterval },
];

const ADVANCED_POLICY_FIELDS: ReadonlyArray<string> = [
  "repeatCount",
  "repeatEveryMin",
  "maxSnoozes",
  "snoozeMinutes",
  "consecutiveMisses",
  "rateThreshold",
  "rateWindowDays",
];

interface SchedulePreset {
  label: string;
  patch: Partial<PlanItemDraft>;
}

const SCHEDULE_PRESETS: ReadonlyArray<SchedulePreset> = [
  {
    label: PLAN_EDITOR_RU.items.presetMorning,
    patch: { scheduleMode: "times", timesText: "08:00" },
  },
  {
    label: PLAN_EDITOR_RU.items.presetMorningEvening,
    patch: { scheduleMode: "times", timesText: "08:00, 20:00" },
  },
  {
    label: PLAN_EDITOR_RU.items.presetThreeTimes,
    patch: { scheduleMode: "times", timesText: "08:00, 14:00, 20:00" },
  },
  {
    label: PLAN_EDITOR_RU.items.presetEvery12Hours,
    patch: {
      scheduleMode: "interval",
      intervalHours: "12",
      anchorTime: "08:00",
    },
  },
];

function isPlanItemKind(value: string): value is PlanItemKind {
  return (
    value === "medication" ||
    value === "procedure" ||
    value === "measurement" ||
    value === "activity"
  );
}

function isScheduleMode(value: string): value is ScheduleMode {
  return value === "times" || value === "interval";
}

export function PlanItemsSection({
  items,
  fieldErrors,
  onAddItem,
  onRemoveItem,
  onDuplicateItem,
  onUpdateItem,
}: PlanItemsSectionProps) {
  const [expandedAdvanced, setExpandedAdvanced] = useState<
    Record<string, boolean>
  >({});

  const toggleWeekday = (index: number, day: number) => {
    const current = items[index];
    if (!current) {
      return;
    }
    const exists = current.daysOfWeek.includes(day);
    const nextDays = exists
      ? current.daysOfWeek.filter((d) => d !== day)
      : [...current.daysOfWeek, day].sort((a, b) => a - b);
    onUpdateItem(index, { daysOfWeek: nextDays });
  };

  const toggleAdvanced = (localId: string, currentlyOpen: boolean) => {
    setExpandedAdvanced((prev) => ({
      ...prev,
      [localId]: !currentlyOpen,
    }));
  };

  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <CardTitle>{RU.planEditor.itemsTitle}</CardTitle>
          <CardDescription>{RU.planEditor.itemsDescription}</CardDescription>
        </div>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          onClick={onAddItem}
          className="shrink-0"
        >
          <Plus className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          <span>{RU.planEditor.addItem}</span>
        </Button>
      </CardHeader>

      <CardContent className="space-y-5">
        {items.map((item, index) => {
          const prefix = `items.${index}`;
          const instructionsError = fieldErrors[`${prefix}.instructions`];
          const daysError = fieldErrors[`${prefix}.daysOfWeek`];
          const hasAdvancedError = ADVANCED_POLICY_FIELDS.some((field) =>
            Boolean(fieldErrors[`${prefix}.${field}`]),
          );
          const isAdvancedOpen =
            Boolean(expandedAdvanced[item.localId]) || hasAdvancedError;

          return (
            <div
              key={item.localId}
              className="space-y-4 rounded-md border border-border bg-canvas p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-ink tabular-nums">
                  {RU.planEditor.itemNumberPrefix} № {index + 1}
                </h3>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => onDuplicateItem(index)}
                  >
                    <Copy
                      className="h-3.5 w-3.5 shrink-0"
                      aria-hidden="true"
                    />
                    <span>{PLAN_EDITOR_RU.items.duplicateButton}</span>
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    disabled={items.length <= 1}
                    onClick={() => onRemoveItem(index)}
                  >
                    <Trash2
                      className="h-3.5 w-3.5 shrink-0"
                      aria-hidden="true"
                    />
                    <span>{RU.planEditor.removeItem}</span>
                  </Button>
                </div>
              </div>

              <div className="grid grid-cols-1 items-end gap-3 md:grid-cols-12">
                <div className="md:col-span-4">
                  <Select
                    label={RU.planEditor.fieldKind}
                    options={ITEM_KIND_OPTIONS}
                    value={item.kind}
                    onChange={(event) => {
                      if (isPlanItemKind(event.target.value)) {
                        onUpdateItem(index, { kind: event.target.value });
                      }
                    }}
                  />
                </div>
                <div className="md:col-span-5">
                  <Input
                    label={RU.planEditor.fieldTitle}
                    value={item.title}
                    maxLength={160}
                    error={fieldErrors[`${prefix}.title`]}
                    onChange={(event) =>
                      onUpdateItem(index, { title: event.target.value })
                    }
                  />
                </div>
                <div className="md:col-span-3">
                  <Input
                    type="number"
                    label={RU.planEditor.fieldWindowMinutes}
                    value={item.windowMinutes}
                    min={15}
                    max={720}
                    error={fieldErrors[`${prefix}.windowMinutes`]}
                    onChange={(event) =>
                      onUpdateItem(index, { windowMinutes: event.target.value })
                    }
                  />
                </div>
              </div>

              <div>
                <label
                  htmlFor={`${item.localId}-instructions`}
                  className="mb-1.5 block text-sm font-medium text-ink"
                >
                  {RU.planEditor.fieldInstructions}
                </label>
                <textarea
                  id={`${item.localId}-instructions`}
                  rows={2}
                  maxLength={2000}
                  value={item.instructions}
                  onChange={(event) =>
                    onUpdateItem(index, { instructions: event.target.value })
                  }
                  className={`block w-full rounded-md border bg-surface px-3 py-2 text-sm text-ink placeholder:text-ink-muted focus:outline-none focus:ring-2 ${
                    instructionsError
                      ? "border-clinical-urgent-border focus:border-clinical-urgent-text focus:ring-clinical-urgent-border/40"
                      : "border-border-strong focus:border-accent focus:ring-accent/20"
                  }`}
                />
                {instructionsError ? (
                  <p
                    role="alert"
                    className="mt-1 text-xs text-clinical-urgent-text"
                  >
                    {instructionsError}
                  </p>
                ) : null}
              </div>

              <div>
                <p className="mb-1.5 text-xs font-medium text-ink-secondary">
                  {PLAN_EDITOR_RU.items.presetsLabel}
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {SCHEDULE_PRESETS.map((preset) => (
                    <Button
                      key={preset.label}
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => onUpdateItem(index, preset.patch)}
                    >
                      {preset.label}
                    </Button>
                  ))}
                </div>
              </div>

              <div className="grid grid-cols-1 items-end gap-3 md:grid-cols-12">
                <div className="md:col-span-3">
                  <Select
                    label={RU.planEditor.fieldScheduleMode}
                    options={SCHEDULE_MODE_OPTIONS}
                    value={item.scheduleMode}
                    onChange={(event) => {
                      if (isScheduleMode(event.target.value)) {
                        onUpdateItem(index, {
                          scheduleMode: event.target.value,
                        });
                      }
                    }}
                  />
                </div>

                {item.scheduleMode === "times" ? (
                  <div className="md:col-span-6">
                    <Input
                      label={RU.planEditor.fieldTimes}
                      placeholder="08:00, 20:00"
                      value={item.timesText}
                      error={fieldErrors[`${prefix}.timesText`]}
                      onChange={(event) =>
                        onUpdateItem(index, { timesText: event.target.value })
                      }
                    />
                  </div>
                ) : (
                  <>
                    <div className="md:col-span-3">
                      <Input
                        type="number"
                        label={RU.planEditor.fieldIntervalHours}
                        value={item.intervalHours}
                        min={1}
                        max={24}
                        error={fieldErrors[`${prefix}.intervalHours`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            intervalHours: event.target.value,
                          })
                        }
                      />
                    </div>
                    <div className="md:col-span-3">
                      <Input
                        label={RU.planEditor.fieldAnchorTime}
                        placeholder="08:00"
                        maxLength={5}
                        value={item.anchorTime}
                        error={fieldErrors[`${prefix}.anchorTime`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            anchorTime: event.target.value,
                          })
                        }
                      />
                    </div>
                  </>
                )}

                <div className="md:col-span-3">
                  <Input
                    type="number"
                    label={RU.planEditor.fieldDurationDays}
                    value={item.durationDays}
                    min={1}
                    max={365}
                    error={fieldErrors[`${prefix}.durationDays`]}
                    onChange={(event) =>
                      onUpdateItem(index, { durationDays: event.target.value })
                    }
                  />
                </div>
              </div>

              <div>
                <p className="mb-1.5 text-sm font-medium text-ink">
                  {RU.planEditor.fieldDaysOfWeek}
                </p>
                <div className="flex flex-wrap gap-1.5">
                  {RU.weekdays.map(({ day, short, full }) => {
                    const active = item.daysOfWeek.includes(day);
                    return (
                      <button
                        key={day}
                        type="button"
                        aria-label={full}
                        aria-pressed={active}
                        onClick={() => toggleWeekday(index, day)}
                        className={`inline-flex h-8 w-10 items-center justify-center rounded-md border text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 ${
                          active
                            ? "border-accent bg-accent-soft text-accent"
                            : "border-border-strong bg-surface text-ink-secondary hover:bg-surface-subtle"
                        }`}
                      >
                        {short}
                      </button>
                    );
                  })}
                </div>
                {daysError ? (
                  <p
                    role="alert"
                    className="mt-1 text-xs text-clinical-urgent-text"
                  >
                    {daysError}
                  </p>
                ) : null}
              </div>

              <div className="border-t border-border pt-3">
                <button
                  type="button"
                  aria-expanded={isAdvancedOpen}
                  onClick={() => toggleAdvanced(item.localId, isAdvancedOpen)}
                  className="inline-flex items-center gap-1.5 text-xs font-semibold text-ink-secondary transition-colors hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
                >
                  {isAdvancedOpen ? (
                    <ChevronUp className="h-4 w-4 shrink-0" aria-hidden="true" />
                  ) : (
                    <ChevronDown
                      className="h-4 w-4 shrink-0"
                      aria-hidden="true"
                    />
                  )}
                  <span>{PLAN_EDITOR_RU.items.advancedToggle}</span>
                </button>

                {isAdvancedOpen ? (
                  <div className="mt-3 space-y-2.5">
                    <p className="text-xs font-medium text-ink-muted">
                      {RU.planEditor.policyHeading}
                    </p>
                    <div className="grid grid-cols-2 items-end gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-7">
                      <Input
                        type="number"
                        label={RU.planEditor.fieldRepeatCount}
                        value={item.repeatCount}
                        min={0}
                        max={5}
                        error={fieldErrors[`${prefix}.repeatCount`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            repeatCount: event.target.value,
                          })
                        }
                      />
                      <Input
                        type="number"
                        label={RU.planEditor.fieldRepeatEveryMin}
                        value={item.repeatEveryMin}
                        min={5}
                        max={120}
                        error={fieldErrors[`${prefix}.repeatEveryMin`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            repeatEveryMin: event.target.value,
                          })
                        }
                      />
                      <Input
                        type="number"
                        label={RU.planEditor.fieldMaxSnoozes}
                        value={item.maxSnoozes}
                        min={0}
                        max={3}
                        error={fieldErrors[`${prefix}.maxSnoozes`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            maxSnoozes: event.target.value,
                          })
                        }
                      />
                      <Input
                        type="number"
                        label={RU.planEditor.fieldSnoozeMinutes}
                        value={item.snoozeMinutes}
                        min={5}
                        max={60}
                        error={fieldErrors[`${prefix}.snoozeMinutes`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            snoozeMinutes: event.target.value,
                          })
                        }
                      />
                      <Input
                        type="number"
                        label={RU.planEditor.fieldConsecutiveMisses}
                        value={item.consecutiveMisses}
                        min={2}
                        max={10}
                        error={fieldErrors[`${prefix}.consecutiveMisses`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            consecutiveMisses: event.target.value,
                          })
                        }
                      />
                      <Input
                        type="number"
                        step="0.05"
                        label={RU.planEditor.fieldRateThreshold}
                        value={item.rateThreshold}
                        min={0.1}
                        max={0.95}
                        error={fieldErrors[`${prefix}.rateThreshold`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            rateThreshold: event.target.value,
                          })
                        }
                      />
                      <Input
                        type="number"
                        label={RU.planEditor.fieldRateWindowDays}
                        value={item.rateWindowDays}
                        min={3}
                        max={30}
                        error={fieldErrors[`${prefix}.rateWindowDays`]}
                        onChange={(event) =>
                          onUpdateItem(index, {
                            rateWindowDays: event.target.value,
                          })
                        }
                      />
                    </div>
                  </div>
                ) : null}
              </div>
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
