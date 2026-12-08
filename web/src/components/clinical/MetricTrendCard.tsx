import { useId } from "react";
import { Activity } from "lucide-react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import type {
  MetricDefResponse,
  MetricEntryResponse,
} from "../../hooks/usePatients";
import { RU } from "../../i18n/ru";
import {
  formatDateTime,
  formatMetricOptionLabel,
  formatMetricRange,
  formatMetricValueWithUnit,
  formatShortDate,
  mapDomainErrorMessage,
} from "../../lib/clinical";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  Select,
  type SelectOption,
} from "../ui";
import { EmptyState, ErrorState, LoadingState } from "./StateViews";

export interface MetricTrendCardProps {
  definitions: ReadonlyArray<MetricDefResponse>;
  entries: ReadonlyArray<MetricEntryResponse>;
  selectedMetricKey: string;
  onSelectMetricKey: (key: string) => void;
  isLoading: boolean;
  isError: boolean;
  error: unknown;
  onRetry: () => void;
}

interface MetricChartPoint {
  dateLabel: string;
  fullDate: string;
  value: number;
}

export function MetricTrendCard({
  definitions,
  entries,
  selectedMetricKey,
  onSelectMetricKey,
  isLoading,
  isError,
  error,
  onRetry,
}: MetricTrendCardProps) {
  const metricSelectId = useId();
  const effectiveDef =
    definitions.find((def) => def.key === selectedMetricKey) ??
    definitions[0] ??
    null;

  const activeMetricKey = effectiveDef?.key ?? "";

  const metricOptions: SelectOption[] = definitions.map((def) => ({
    value: def.key,
    label: formatMetricOptionLabel(def.title, def.unit),
  }));

  const filteredEntries = activeMetricKey
    ? entries.filter((entry) => entry.metric_key === activeMetricKey)
    : entries;

  const chartData: MetricChartPoint[] = [...filteredEntries]
    .sort(
      (a, b) =>
        new Date(a.measured_at).getTime() - new Date(b.measured_at).getTime(),
    )
    .map((entry) => ({
      dateLabel: formatShortDate(entry.measured_at),
      fullDate: formatDateTime(entry.measured_at),
      value: entry.value,
    }));

  const unitLabel = effectiveDef?.unit ?? "";

  const yDomain: [number, number] | undefined = (() => {
    if (chartData.length === 0) return undefined;
    const values = chartData.map((point) => point.value);
    let lo = Math.min(...values);
    let hi = Math.max(...values);
    if (effectiveDef) {
      lo = Math.min(lo, effectiveDef.min_value);
      hi = Math.max(hi, effectiveDef.max_value);
    }
    const minBound = lo <= 0 ? Math.floor(lo) : Math.floor(lo - 1);
    const maxBound =
      hi >= 10 && Number.isInteger(hi) ? hi : Math.ceil(hi + 0.5);
    return [minBound, maxBound];
  })();

  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <CardTitle>{RU.patientDetail.metricsTitle}</CardTitle>
          <CardDescription>
            {RU.patientDetail.metricsDescription}
            {effectiveDef ? (
              <span className="mt-0.5 block tabular-nums text-ink-muted sm:mt-0 sm:ml-2 sm:inline-block">
                {RU.patientDetail.metricNormalRange}{" "}
                {formatMetricRange(
                  effectiveDef.min_value,
                  effectiveDef.max_value,
                  effectiveDef.unit,
                )}
              </span>
            ) : null}
          </CardDescription>
        </div>

        {metricOptions.length > 0 ? (
          <div className="flex w-full flex-col gap-1.5 sm:w-auto sm:shrink-0 sm:flex-row sm:items-center sm:gap-2.5">
            <label
              htmlFor={metricSelectId}
              className="shrink-0 text-xs font-medium text-ink-secondary"
            >
              {RU.patientDetail.metricSelectLabel}
            </label>
            <div className="w-full sm:w-64">
              <Select
                id={metricSelectId}
                options={metricOptions}
                value={activeMetricKey}
                onChange={(event) => onSelectMetricKey(event.target.value)}
              />
            </div>
          </div>
        ) : null}
      </CardHeader>

      <CardContent>
        {isLoading ? (
          <LoadingState />
        ) : isError ? (
          <ErrorState
            message={mapDomainErrorMessage(
              error,
              RU.patientDetail.metricsLoadError,
            )}
            onRetry={onRetry}
          />
        ) : chartData.length === 0 ? (
          <EmptyState
            icon={Activity}
            title={RU.patientDetail.metricsEmptyTitle}
            description={RU.patientDetail.metricsEmptyDescription}
          />
        ) : (
          <div className="w-full">
            <ResponsiveContainer width="100%" height={260} minWidth={0}>
              <LineChart
                data={chartData}
                margin={{ top: 8, right: 16, left: 0, bottom: 8 }}
              >
                <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                <XAxis
                  dataKey="dateLabel"
                  tick={{ fill: "#475569", fontSize: 12 }}
                  axisLine={{ stroke: "#CBD5E1" }}
                  tickLine={false}
                />
                <YAxis
                  domain={yDomain}
                  tick={{ fill: "#475569", fontSize: 12 }}
                  axisLine={{ stroke: "#CBD5E1" }}
                  tickLine={false}
                  width={48}
                />
                <Tooltip
                  separator=": "
                  formatter={(rawValue: number | string) => [
                    formatMetricValueWithUnit(rawValue, unitLabel),
                    effectiveDef?.title ?? RU.patientDetail.metricSelectLabel,
                  ]}
                  labelFormatter={(_label, payload) => {
                    const entry: unknown = payload?.[0]?.payload;
                    if (
                      typeof entry === "object" &&
                      entry !== null &&
                      "fullDate" in entry &&
                      typeof entry.fullDate === "string"
                    ) {
                      return entry.fullDate;
                    }
                    return "";
                  }}
                />
                {effectiveDef ? (
                  <ReferenceLine
                    y={effectiveDef.max_value}
                    stroke="#B45309"
                    strokeDasharray="4 4"
                  />
                ) : null}
                {effectiveDef ? (
                  <ReferenceLine
                    y={effectiveDef.min_value}
                    stroke="#475569"
                    strokeDasharray="4 4"
                  />
                ) : null}
                <Line
                  type="monotone"
                  dataKey="value"
                  stroke="#0F766E"
                  strokeWidth={2}
                  dot={{ r: 3, fill: "#0F766E" }}
                  activeDot={{ r: 5, fill: "#0F766E" }}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
