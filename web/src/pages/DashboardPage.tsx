import { useEffect, useRef, useState } from "react";
import { BarChart3, Download, TrendingUp } from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { apiClient, extractApiError } from "../api/client";
import { PageHeader } from "../components/clinical/PageHeader";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/clinical/StateViews";
import {
  Alert,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../components/ui";
import { useMetricsOverview } from "../hooks/useClinicalWork";
import { RU } from "../i18n/ru";
import {
  formatMinutes,
  formatPercent,
  formatShortDate,
  getEscalationReasonLabel,
  mapDomainErrorMessage,
} from "../lib/clinical";

type DashboardDays = 7 | 14 | 30;

const PERIOD_OPTIONS: ReadonlyArray<{ value: DashboardDays; label: string }> = [
  { value: 7, label: RU.dashboard.period7 },
  { value: 14, label: RU.dashboard.period14 },
  { value: 30, label: RU.dashboard.period30 },
];

function getEscalationBarColor(reason: string): string {
  if (reason === "red_flag") {
    return "#B91C1C";
  }
  if (reason === "sla" || reason === "unreachable") {
    return "#B45309";
  }
  return "#0F766E";
}

export function DashboardPage() {
  const [days, setDays] = useState<DashboardDays>(30);
  const [exportingCsv, setExportingCsv] = useState(false);
  const [csvError, setCsvError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  const csvAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      csvAbortRef.current?.abort();
      csvAbortRef.current = null;
    };
  }, []);

  const overviewQuery = useMetricsOverview(days);
  const data = overviewQuery.data;

  const handleExportCsv = async () => {
    if (exportingCsv) {
      return;
    }
    csvAbortRef.current?.abort();
    const controller = new AbortController();
    csvAbortRef.current = controller;

    setCsvError(null);
    setExportingCsv(true);

    let objectUrl: string | null = null;
    try {
      const {
        data: csvText,
        error,
        response,
      } = await apiClient.GET("/api/v1/metrics/export.csv", {
        params: { query: { days } },
        parseAs: "text",
        signal: controller.signal,
      });

      if (controller.signal.aborted || !mountedRef.current) {
        return;
      }

      if (!response.ok || typeof csvText !== "string") {
        setCsvError(
          mapDomainErrorMessage(
            extractApiError(error, response),
            RU.dashboard.csvError,
          ),
        );
        return;
      }

      const blob = new Blob([csvText], { type: "text/csv;charset=utf-8" });
      objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = "adherence_metrics.csv";
      link.style.display = "none";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
    } catch (err) {
      if (controller.signal.aborted || !mountedRef.current) {
        return;
      }
      setCsvError(mapDomainErrorMessage(err, RU.dashboard.csvError));
    } finally {
      if (objectUrl !== null) {
        URL.revokeObjectURL(objectUrl);
      }
      if (csvAbortRef.current === controller) {
        csvAbortRef.current = null;
      }
      if (mountedRef.current) {
        setExportingCsv(false);
      }
    }
  };

  const dailySeries = (data?.daily_series ?? []).map((point) => ({
    dateLabel: formatShortDate(point.date),
    rawDate: point.date,
    ratePct:
      point.adherence_rate !== null && point.adherence_rate !== undefined
        ? Math.round(point.adherence_rate * 100)
        : null,
    taken: point.taken,
    skipped: point.skipped,
    missed: point.missed,
  }));

  const escalationsByReason = Object.entries(data?.escalations_by_reason ?? {})
    .filter(([, count]) => count > 0)
    .map(([reason, count]) => ({
      reason,
      label: getEscalationReasonLabel(reason),
      count,
    }));

  const kpiCards = data
    ? [
        {
          key: "adherence",
          label: RU.dashboard.kpiAdherence,
          value: formatPercent(data.adherence_rate),
          hint: RU.dashboard.kpiAdherenceHint,
        },
        {
          key: "onTime",
          label: RU.dashboard.kpiOnTime,
          value: formatPercent(data.on_time_rate),
          hint: RU.dashboard.kpiOnTimeHint,
        },
        {
          key: "delivery60s",
          label: RU.dashboard.kpiDelivery60s,
          value: formatPercent(data.delivery_within_60s_rate),
          hint: RU.dashboard.kpiDelivery60sHint,
        },
        {
          key: "remoteResolution",
          label: RU.dashboard.kpiRemoteResolution,
          value: formatPercent(data.remote_resolution_rate),
          hint: RU.dashboard.kpiRemoteResolutionHint,
        },
        {
          key: "avgResponse",
          label: RU.dashboard.kpiAvgResponse,
          value: formatMinutes(data.avg_first_response_min),
          hint: RU.dashboard.kpiAvgResponseHint,
        },
      ]
    : [];

  return (
    <div className="space-y-6">
      <PageHeader
        title={RU.routes.dashboard.title}
        actions={
          <>
            <div
              role="group"
              aria-label={RU.dashboard.periodLabel}
              className="inline-flex overflow-hidden rounded-md border border-border-strong bg-surface shadow-xs"
            >
              {PERIOD_OPTIONS.map((option) => {
                const isSelected = days === option.value;
                return (
                  <button
                    key={option.value}
                    type="button"
                    aria-pressed={isSelected}
                    onClick={() => setDays(option.value)}
                    className={`h-8 px-3 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent ${
                      isSelected
                        ? "bg-accent text-white"
                        : "text-ink-secondary hover:bg-surface-subtle hover:text-ink"
                    }`}
                  >
                    {option.label}
                  </button>
                );
              })}
            </div>

            <Button
              type="button"
              variant="secondary"
              size="sm"
              loading={exportingCsv}
              onClick={() => void handleExportCsv()}
            >
              {!exportingCsv ? (
                <Download className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
              ) : null}
              <span>
                {exportingCsv
                  ? RU.dashboard.downloadingCsv
                  : RU.dashboard.downloadCsv}
              </span>
            </Button>
          </>
        }
      />

      {csvError ? <Alert variant="error">{csvError}</Alert> : null}

      {overviewQuery.isLoading ? (
        <LoadingState />
      ) : overviewQuery.isError || !data ? (
        <ErrorState
          message={mapDomainErrorMessage(
            overviewQuery.error,
            RU.dashboard.loadError,
          )}
          onRetry={() => void overviewQuery.refetch()}
        />
      ) : (
        <div className="space-y-6">
          <section className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3 2xl:grid-cols-5">
            {kpiCards.map((kpi) => (
              <Card key={kpi.key} className="flex flex-col">
                <CardContent className="flex flex-1 flex-col justify-between px-5 py-4">
                  <div>
                    <p className="min-h-[3rem] break-words text-xs font-medium text-ink-secondary">
                      {kpi.label}
                    </p>
                    <p className="mt-1.5 text-2xl font-semibold tabular-nums text-ink">
                      {kpi.value}
                    </p>
                  </div>
                  <p className="mt-2 min-h-[2rem] text-xs text-ink-muted">
                    {kpi.hint}
                  </p>
                </CardContent>
              </Card>
            ))}
          </section>

          <section className="grid grid-cols-1 gap-6 xl:grid-cols-2 2xl:grid-cols-3">
            <Card className="2xl:col-span-2">
              <CardHeader className="xl:min-h-[6.5rem]">
                <CardTitle>{RU.dashboard.adherenceChartTitle}</CardTitle>
                <CardDescription>
                  {RU.dashboard.adherenceChartDescription}
                </CardDescription>
              </CardHeader>
              <CardContent>
                {dailySeries.length === 0 ? (
                  <EmptyState
                    icon={TrendingUp}
                    title={RU.dashboard.adherenceChartEmptyTitle}
                    description={RU.dashboard.adherenceChartEmptyDescription}
                  />
                ) : (
                  <div className="w-full">
                    <ResponsiveContainer width="100%" height={260} minWidth={0}>
                      <AreaChart
                        data={dailySeries}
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
                          domain={[0, 100]}
                          tickFormatter={(value: number) => `${value}%`}
                          tick={{ fill: "#475569", fontSize: 12 }}
                          axisLine={{ stroke: "#CBD5E1" }}
                          tickLine={false}
                          width={48}
                        />
                        <Tooltip
                          separator=": "
                          formatter={(rawValue: number | string) => [
                            `${rawValue}%`,
                            RU.dashboard.adherenceSeriesLabel,
                          ]}
                        />
                        <Area
                          type="monotone"
                          dataKey="ratePct"
                          stroke="#0F766E"
                          strokeWidth={2}
                          fill="#F0FDFA"
                          connectNulls
                        />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                )}
              </CardContent>
            </Card>

            <Card className="2xl:col-span-1">
              <CardHeader className="xl:min-h-[6.5rem]">
                <CardTitle>{RU.dashboard.escalationsChartTitle}</CardTitle>
                <CardDescription>
                  {RU.dashboard.escalationsChartDescription}
                </CardDescription>
              </CardHeader>
              <CardContent>
                {escalationsByReason.length === 0 ? (
                  <EmptyState
                    icon={BarChart3}
                    title={RU.dashboard.escalationsChartEmptyTitle}
                    description={RU.dashboard.escalationsChartEmptyDescription}
                  />
                ) : (
                  <div className="w-full">
                    <ResponsiveContainer width="100%" height={260} minWidth={0}>
                      <BarChart
                        data={escalationsByReason}
                        layout="vertical"
                        margin={{ top: 8, right: 16, left: 8, bottom: 8 }}
                      >
                        <CartesianGrid strokeDasharray="3 3" stroke="#E2E8F0" />
                        <XAxis
                          type="number"
                          allowDecimals={false}
                          tick={{ fill: "#475569", fontSize: 12 }}
                          axisLine={{ stroke: "#CBD5E1" }}
                          tickLine={false}
                        />
                        <YAxis
                          type="category"
                          dataKey="label"
                          width={140}
                          tick={{ fill: "#475569", fontSize: 11 }}
                          axisLine={{ stroke: "#CBD5E1" }}
                          tickLine={false}
                        />
                        <Tooltip
                          separator=": "
                          formatter={(rawValue: number | string) => [
                            String(rawValue),
                            RU.dashboard.escalationsSeriesLabel,
                          ]}
                        />
                        <Bar dataKey="count" radius={[0, 4, 4, 0]}>
                          {escalationsByReason.map((entry) => (
                            <Cell
                              key={entry.reason}
                              fill={getEscalationBarColor(entry.reason)}
                            />
                          ))}
                        </Bar>
                      </BarChart>
                    </ResponsiveContainer>
                  </div>
                )}
              </CardContent>
            </Card>
          </section>
        </div>
      )}
    </div>
  );
}
