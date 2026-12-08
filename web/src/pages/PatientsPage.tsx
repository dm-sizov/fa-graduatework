import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Plus, Users } from "lucide-react";

import { PageHeader } from "../components/clinical/PageHeader";
import {
  EmptyState,
  ErrorState,
  LoadingState,
} from "../components/clinical/StateViews";
import {
  Alert,
  Badge,
  Button,
  Card,
  CardContent,
  Input,
  Select,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
  type SelectOption,
} from "../components/ui";
import {
  usePatientsInfinite,
  type PatientStatus,
  type PatientSummary,
} from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  formatPercent,
  formatTimezoneLabel,
  getPatientStatusBadge,
  mapDomainErrorMessage,
} from "../lib/clinical";
import { CreatePatientModal } from "./CreatePatientModal";

type StatusFilterValue = PatientStatus | "all";

const STATUS_FILTER_OPTIONS: ReadonlyArray<SelectOption> = [
  { value: "all", label: RU.patientStatus.all },
  { value: "active", label: RU.patientStatus.active },
  { value: "invited", label: RU.patientStatus.invited },
  { value: "paused", label: RU.patientStatus.paused },
  { value: "unreachable", label: RU.patientStatus.unreachable },
  { value: "withdrawn", label: RU.patientStatus.withdrawn },
];

function isStatusFilterValue(value: string): value is StatusFilterValue {
  return (
    value === "all" ||
    value === "invited" ||
    value === "active" ||
    value === "paused" ||
    value === "unreachable" ||
    value === "withdrawn"
  );
}

export function PatientsPage() {
  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilterValue>("all");
  const [createOpen, setCreateOpen] = useState(false);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 250);
    return () => {
      window.clearTimeout(timer);
    };
  }, [searchInput]);

  const patientsQuery = usePatientsInfinite({
    status: statusFilter,
    search: debouncedSearch,
  });

  const patients: PatientSummary[] =
    patientsQuery.data?.pages.flatMap((page) => page.items) ?? [];

  const hasFilters = statusFilter !== "all" || debouncedSearch.length > 0;

  const handleResetFilters = () => {
    setSearchInput("");
    setDebouncedSearch("");
    setStatusFilter("all");
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title={RU.routes.patients.title}
        actions={
          <Button
            type="button"
            variant="primary"
            onClick={() => setCreateOpen(true)}
          >
            <Plus className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{RU.patients.newPatient}</span>
          </Button>
        }
      />

      <Card>
        <CardContent className="grid grid-cols-1 gap-4 py-4 sm:grid-cols-12">
          <div className="sm:col-span-8">
            <Input
              label={RU.patients.searchLabel}
              placeholder={RU.patients.searchPlaceholder}
              value={searchInput}
              maxLength={120}
              onChange={(event) => setSearchInput(event.target.value)}
            />
          </div>
          <div className="sm:col-span-4">
            <Select
              label={RU.patients.statusFilterLabel}
              options={STATUS_FILTER_OPTIONS}
              value={statusFilter}
              onChange={(event) => {
                const next = event.target.value;
                if (isStatusFilterValue(next)) {
                  setStatusFilter(next);
                }
              }}
            />
          </div>
        </CardContent>
      </Card>

      {patientsQuery.isLoading ? (
        <LoadingState />
      ) : patientsQuery.isError && !patientsQuery.data ? (
        <ErrorState
          message={mapDomainErrorMessage(
            patientsQuery.error,
            RU.patients.loadError,
          )}
          onRetry={() => void patientsQuery.refetch()}
        />
      ) : (
        <div className="space-y-4">
          {patientsQuery.isError ? (
            <Alert variant="warning">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  {mapDomainErrorMessage(
                    patientsQuery.error,
                    RU.patients.loadError,
                  )}
                </span>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => void patientsQuery.refetch()}
                >
                  {RU.common.retry}
                </Button>
              </div>
            </Alert>
          ) : null}

          {patients.length === 0 ? (
            <EmptyState
              icon={Users}
              title={RU.patients.emptyTitle}
              description={
                hasFilters
                  ? RU.patients.emptyFilteredDescription
                  : RU.patients.emptyInitialDescription
              }
              action={
                hasFilters ? (
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={handleResetFilters}
                  >
                    {RU.patients.resetFilters}
                  </Button>
                ) : (
                  <Button
                    type="button"
                    variant="primary"
                    onClick={() => setCreateOpen(true)}
                  >
                    {RU.patients.newPatient}
                  </Button>
                )
              }
            />
          ) : (
            <>
              <div className="space-y-3 md:hidden">
                {patients.map((patient) => {
                  const statusBadge = getPatientStatusBadge(patient.status);
                  return (
                    <Card key={patient.id}>
                      <CardContent className="space-y-3 py-4">
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <Link
                              to={`/patients/${patient.id}`}
                              className="block break-words text-sm font-semibold text-ink transition-colors hover:text-accent"
                            >
                              {patient.display_name}
                            </Link>
                          </div>
                          <Badge
                            variant={statusBadge.variant}
                            className="shrink-0 whitespace-nowrap"
                          >
                            {statusBadge.label}
                          </Badge>
                        </div>

                        <div className="grid grid-cols-2 gap-2 rounded-md border border-border bg-canvas px-3 py-2 text-xs">
                          <div>
                            <p className="text-ink-muted">
                              {RU.patients.colAdherence7d}
                            </p>
                            <p className="mt-0.5 font-semibold tabular-nums text-ink">
                              {formatPercent(patient.adherence_7d)}
                            </p>
                          </div>
                          <div>
                            <p className="text-ink-muted">
                              {RU.patients.colTimezone}
                            </p>
                            <p className="mt-0.5 truncate text-ink-secondary">
                              {formatTimezoneLabel(patient.timezone)}
                            </p>
                          </div>
                        </div>

                        {patient.open_escalations > 0 ||
                        patient.open_consultations > 0 ? (
                          <div className="flex flex-wrap items-center gap-1.5">
                            {patient.open_escalations > 0 ? (
                              <Badge variant="urgent">
                                {RU.patients.escalationsShort}:{" "}
                                {patient.open_escalations}
                              </Badge>
                            ) : null}
                            {patient.open_consultations > 0 ? (
                              <Badge variant="watch">
                                {RU.patients.consultationsShort}:{" "}
                                {patient.open_consultations}
                              </Badge>
                            ) : null}
                          </div>
                        ) : null}

                        <div className="flex items-center justify-end gap-4 border-t border-border pt-2.5 text-xs font-medium">
                          <Link
                            to={`/patients/${patient.id}`}
                            className="text-accent transition-colors hover:text-accent-hover"
                          >
                            {RU.patients.actionCard}
                          </Link>
                          {patient.status !== "withdrawn" ? (
                            <Link
                              to={`/patients/${patient.id}/plan`}
                              className="text-ink-secondary transition-colors hover:text-ink"
                            >
                              {RU.patients.actionPlan}
                            </Link>
                          ) : null}
                        </div>
                      </CardContent>
                    </Card>
                  );
                })}
              </div>

              <div className="hidden md:block">
                <Table>
                  <TableHead>
                    <TableRow>
                      <TableHeaderCell>{RU.patients.colPatient}</TableHeaderCell>
                      <TableHeaderCell>{RU.patients.colStatus}</TableHeaderCell>
                      <TableHeaderCell className="whitespace-nowrap">
                        {RU.patients.colAdherence7d}
                      </TableHeaderCell>
                      <TableHeaderCell>{RU.patients.colAlerts}</TableHeaderCell>
                      <TableHeaderCell>
                        {RU.patients.colTimezone}
                      </TableHeaderCell>
                      <TableHeaderCell className="text-right">
                        {RU.patients.colActions}
                      </TableHeaderCell>
                    </TableRow>
                  </TableHead>
                  <TableBody>
                    {patients.map((patient) => {
                      const statusBadge = getPatientStatusBadge(patient.status);
                      return (
                        <TableRow key={patient.id}>
                          <TableCell>
                            <div className="min-w-0">
                              <Link
                                to={`/patients/${patient.id}`}
                                className="font-medium text-ink transition-colors hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
                              >
                                {patient.display_name}
                              </Link>
                            </div>
                          </TableCell>
                          <TableCell>
                            <Badge variant={statusBadge.variant}>
                              {statusBadge.label}
                            </Badge>
                          </TableCell>
                          <TableCell className="font-medium tabular-nums">
                            {formatPercent(patient.adherence_7d)}
                          </TableCell>
                          <TableCell>
                            {patient.open_escalations > 0 ||
                            patient.open_consultations > 0 ? (
                              <div className="flex flex-wrap items-center gap-1.5">
                                {patient.open_escalations > 0 ? (
                                  <Badge variant="urgent">
                                    {RU.patients.escalationsShort}:{" "}
                                    {patient.open_escalations}
                                  </Badge>
                                ) : null}
                                {patient.open_consultations > 0 ? (
                                  <Badge variant="watch">
                                    {RU.patients.consultationsShort}:{" "}
                                    {patient.open_consultations}
                                  </Badge>
                                ) : null}
                              </div>
                            ) : (
                              <span className="text-ink-muted">
                                {RU.common.noData}
                              </span>
                            )}
                          </TableCell>
                          <TableCell className="text-xs text-ink-secondary">
                            {formatTimezoneLabel(patient.timezone)}
                          </TableCell>
                          <TableCell className="text-right">
                            <div className="flex items-center justify-end gap-3 text-xs font-medium">
                              <Link
                                to={`/patients/${patient.id}`}
                                className="text-accent transition-colors hover:text-accent-hover"
                              >
                                {RU.patients.actionCard}
                              </Link>
                              {patient.status !== "withdrawn" ? (
                                <Link
                                  to={`/patients/${patient.id}/plan`}
                                  className="text-ink-secondary transition-colors hover:text-ink"
                                >
                                  {RU.patients.actionPlan}
                                </Link>
                              ) : null}
                            </div>
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              </div>

              {patientsQuery.hasNextPage ? (
                <div className="flex justify-center">
                  <Button
                    type="button"
                    variant="secondary"
                    loading={patientsQuery.isFetchingNextPage}
                    onClick={() => void patientsQuery.fetchNextPage()}
                  >
                    {patientsQuery.isFetchingNextPage
                      ? RU.common.loadingMore
                      : RU.common.loadMore}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </div>
      )}

      <CreatePatientModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
      />
    </div>
  );
}
