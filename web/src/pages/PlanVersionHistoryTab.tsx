import { History } from "lucide-react";

import { EmptyState } from "../components/clinical/StateViews";
import { Badge, Card, CardContent } from "../components/ui";
import type { PlanVersionDetail } from "../hooks/usePatients";
import { PLAN_EDITOR_RU } from "../i18n/planEditor";
import { RU } from "../i18n/ru";
import { formatDateTime, getPlanItemKindLabel } from "../lib/clinical";

export interface PlanVersionHistoryTabProps {
  versions: ReadonlyArray<PlanVersionDetail>;
  currentVersionId?: string | null;
}

function formatScheduleSummary(schedule: Record<string, unknown>): string {
  const timesRaw = schedule["times"];
  if (Array.isArray(timesRaw) && timesRaw.length > 0) {
    const validTimes = timesRaw.filter((t): t is string => typeof t === "string");
    if (validTimes.length > 0) {
      return validTimes.join(", ");
    }
  }
  const interval = schedule["interval_hours"];
  const anchor = schedule["anchor_time"];
  if (typeof interval === "number" && typeof anchor === "string") {
    return PLAN_EDITOR_RU.history.formatIntervalSchedule(interval, anchor);
  }
  return RU.common.noData;
}

export function PlanVersionHistoryTab({
  versions,
  currentVersionId,
}: PlanVersionHistoryTabProps) {
  if (versions.length === 0) {
    return (
      <EmptyState
        icon={History}
        title={RU.planEditor.historyEmptyTitle}
        description={RU.planEditor.historyEmptyDescription}
      />
    );
  }

  return (
    <div className="space-y-4">
      {versions.map((version, index) => {
        const isCurrent =
          currentVersionId !== null && currentVersionId !== undefined
            ? version.id === currentVersionId
            : index === 0;

        return (
          <Card key={version.id}>
            <CardContent className="space-y-3 py-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={isCurrent ? "accent" : "neutral"}>
                    v{version.number}
                  </Badge>
                  {isCurrent ? (
                    <Badge variant="ok">
                      {RU.planEditor.historyCurrentBadge}
                    </Badge>
                  ) : null}
                </div>
                <span className="text-xs tabular-nums text-ink-secondary">
                  {formatDateTime(version.created_at)}
                </span>
              </div>

              <p className="whitespace-pre-wrap break-words text-sm text-ink">
                {version.change_note.trim().length > 0
                  ? version.change_note
                  : RU.planEditor.historyNoNote}
              </p>

              <div className="flex flex-wrap gap-3 text-xs tabular-nums text-ink-secondary">
                <span>
                  {RU.planEditor.historyCountItems}:{" "}
                  <strong className="font-medium text-ink">
                    {version.items.length}
                  </strong>
                </span>
                <span>
                  {RU.planEditor.historyCountMetrics}:{" "}
                  <strong className="font-medium text-ink">
                    {version.metrics.length}
                  </strong>
                </span>
                <span>
                  {RU.planEditor.historyCountCheckins}:{" "}
                  <strong className="font-medium text-ink">
                    {version.checkins.length}
                  </strong>
                </span>
                <span>
                  {RU.planEditor.historyCountRules}:{" "}
                  <strong className="font-medium text-ink">
                    {version.triage_rules.length}
                  </strong>
                </span>
                <span>
                  {RU.planEditor.historyCountFaq}:{" "}
                  <strong className="font-medium text-ink">
                    {version.faq.length}
                  </strong>
                </span>
              </div>

              {version.items.length > 0 ? (
                <details className="rounded-md border border-border bg-canvas px-3.5 py-2.5 text-sm">
                  <summary className="cursor-pointer text-xs font-medium text-ink-secondary hover:text-ink">
                    {RU.planEditor.historyDetailsToggle} ({version.items.length})
                  </summary>
                  <ul className="mt-2.5 space-y-2 border-t border-border pt-2.5">
                    {version.items.map((item) => (
                      <li
                        key={item.id}
                        className="flex flex-col gap-0.5 sm:flex-row sm:items-center sm:justify-between"
                      >
                        <div className="min-w-0">
                          <span className="font-medium text-ink">
                            {item.title}
                          </span>
                          <span className="ml-2 text-xs text-ink-muted">
                            {getPlanItemKindLabel(item.kind)}
                          </span>
                        </div>
                        <span className="text-xs tabular-nums text-ink-secondary">
                          {formatScheduleSummary(item.schedule)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </CardContent>
          </Card>
        );
      })}
    </div>
  );
}
