import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { CalendarCheck2 } from "lucide-react";

import { EmptyState } from "../components/clinical/StateViews";
import {
  Alert,
  Badge,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
} from "../components/ui";
import type { PatientDetailResponse } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  formatDateTime,
  formatPercent,
  getDoseStatusBadge,
  getSkipReasonLabel,
} from "../lib/clinical";

export interface PatientKpiAndDoseSectionProps {
  detail: PatientDetailResponse;
  children?: ReactNode;
}

export function PatientKpiAndDoseSection({
  detail,
  children,
}: PatientKpiAndDoseSectionProps) {
  const doseLog = detail.dose_log ?? [];

  return (
    <>
      {detail.open_escalations.length > 0 ? (
        <Alert variant="warning">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="tabular-nums">
              {RU.patientDetail.openEscalationsNotice}{" "}
              <strong className="font-semibold">
                {detail.open_escalations.length}
              </strong>
            </span>
            <Link
              to={`/escalations?patient_id=${encodeURIComponent(detail.patient.id)}`}
              className="text-xs font-medium underline underline-offset-2 hover:text-ink"
            >
              {RU.patientDetail.goToEscalations}
            </Link>
          </div>
        </Alert>
      ) : null}

      <section className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Card>
          <CardContent className="py-4">
            <p className="text-xs font-medium text-ink-secondary">
              {RU.patientDetail.kpiAdherencePrefix} (
              {detail.adherence_summary.period_days}{" "}
              {RU.patientDetail.kpiDaysSuffix})
            </p>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-ink">
              {formatPercent(detail.adherence_summary.adherence_rate)}
            </p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="py-4">
            <p className="text-xs font-medium text-ink-secondary">
              {RU.patientDetail.kpiTaken}
            </p>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-clinical-ok-text">
              {detail.adherence_summary.taken}
            </p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="py-4">
            <p className="text-xs font-medium text-ink-secondary">
              {RU.patientDetail.kpiMissed}
            </p>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-clinical-urgent-text">
              {detail.adherence_summary.missed}
            </p>
          </CardContent>
        </Card>
        <Card>
          <CardContent className="py-4">
            <p className="text-xs font-medium text-ink-secondary">
              {RU.patientDetail.kpiSkipped}
            </p>
            <p className="mt-1.5 text-2xl font-semibold tabular-nums text-clinical-watch-text">
              {detail.adherence_summary.skipped}
            </p>
          </CardContent>
        </Card>
      </section>

      {children}

      <Card>
        <CardHeader>
          <CardTitle>{RU.patientDetail.doseLogTitle}</CardTitle>
        </CardHeader>
        <CardContent>
          {doseLog.length === 0 ? (
            <EmptyState
              icon={CalendarCheck2}
              title={RU.patientDetail.doseLogEmptyTitle}
              description={RU.patientDetail.doseLogEmptyDescription}
            />
          ) : (
            <Table>
              <TableHead>
                <TableRow>
                  <TableHeaderCell>
                    {RU.patientDetail.colDoseDate}
                  </TableHeaderCell>
                  <TableHeaderCell>
                    {RU.patientDetail.colDoseItem}
                  </TableHeaderCell>
                  <TableHeaderCell>
                    {RU.patientDetail.colDoseStatus}
                  </TableHeaderCell>
                  <TableHeaderCell>
                    {RU.patientDetail.colDoseNote}
                  </TableHeaderCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {doseLog.map((entry) => {
                  const doseBadge = getDoseStatusBadge(entry.status);
                  const skipLabel = getSkipReasonLabel(entry.skip_reason);
                  const noteText = skipLabel
                    ? skipLabel
                    : entry.snooze_count > 0
                      ? `${RU.patientDetail.doseSnoozeCountPrefix} ${entry.snooze_count}`
                      : RU.common.noData;

                  return (
                    <TableRow key={entry.id}>
                      <TableCell className="whitespace-nowrap tabular-nums">
                        {formatDateTime(entry.due_at)}
                      </TableCell>
                      <TableCell className="font-medium text-ink">
                        {entry.plan_item_title}
                      </TableCell>
                      <TableCell>
                        <Badge variant={doseBadge.variant}>
                          {doseBadge.label}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-xs text-ink-secondary">
                        {noteText}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </>
  );
}
