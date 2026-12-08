import { useEffect, useId, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  Check,
  CheckCheck,
  MessageSquare,
  MessageSquarePlus,
  ShieldAlert,
  X,
} from "lucide-react";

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
  CardFooter,
  Select,
  Tabs,
  type SelectOption,
  type TabItem,
} from "../components/ui";
import {
  useAckEscalation,
  useCloseEscalation,
  useCreateDoctorConsultation,
  useEscalationsInfinite,
  type EscalationDetail,
  type EscalationReason,
  type EscalationStatus,
} from "../hooks/useClinicalWork";
import { usePatientDetail } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  formatDateTime,
  getEscalationContextEntries,
  getEscalationReasonLabel,
  getEscalationStatusBadge,
  getTriageBadge,
  mapDomainErrorMessage,
} from "../lib/clinical";

type ReasonFilterValue = EscalationReason | "all";

const STATUS_TABS: ReadonlyArray<TabItem<EscalationStatus>> = [
  { value: "open", label: RU.escalationStatus.open },
  { value: "ack", label: RU.escalationStatus.ack },
  { value: "closed", label: RU.escalationStatus.closed },
];

const REASON_FILTER_OPTIONS: ReadonlyArray<SelectOption> = [
  { value: "all", label: RU.escalationReason.all },
  { value: "red_flag", label: RU.escalationReason.red_flag },
  { value: "miss_streak", label: RU.escalationReason.miss_streak },
  { value: "low_rate", label: RU.escalationReason.low_rate },
  { value: "unreachable", label: RU.escalationReason.unreachable },
  { value: "sla", label: RU.escalationReason.sla },
  { value: "delivery_dead", label: RU.escalationReason.delivery_dead },
];

function isReasonFilterValue(value: string): value is ReasonFilterValue {
  return (
    value === "all" ||
    value === "miss_streak" ||
    value === "low_rate" ||
    value === "red_flag" ||
    value === "unreachable" ||
    value === "sla" ||
    value === "delivery_dead"
  );
}

export function EscalationsPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const reasonSelectId = useId();
  const patientIdParamRaw = searchParams.get("patient_id");
  const patientIdParam =
    patientIdParamRaw && patientIdParamRaw.trim().length > 0
      ? patientIdParamRaw.trim()
      : null;

  const [statusTab, setStatusTab] = useState<EscalationStatus>("open");
  const [reasonFilter, setReasonFilter] = useState<ReasonFilterValue>("all");
  const [activeAction, setActiveAction] = useState<{
    id: string;
    type: "ack" | "close" | "consult";
  } | null>(null);
  const [cardErrors, setCardErrors] = useState<Record<string, string>>({});
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const escalationsQuery = useEscalationsInfinite(
    statusTab,
    reasonFilter,
    patientIdParam,
  );
  const filteredPatientQuery = usePatientDetail(patientIdParam ?? undefined);
  const ackMutation = useAckEscalation();
  const closeMutation = useCloseEscalation();
  const createConsultation = useCreateDoctorConsultation();

  const items: EscalationDetail[] =
    escalationsQuery.data?.pages.flatMap((page) => page.items) ?? [];

  const clearCardError = (id: string) => {
    setCardErrors((prev) => {
      if (!(id in prev)) {
        return prev;
      }
      const next = { ...prev };
      delete next[id];
      return next;
    });
  };

  const handleAck = async (escalationId: string) => {
    if (activeAction !== null) {
      return;
    }
    clearCardError(escalationId);
    setActiveAction({ id: escalationId, type: "ack" });
    try {
      await ackMutation.mutateAsync(escalationId);
    } catch (error) {
      if (!mountedRef.current) {
        return;
      }
      setCardErrors((prev) => ({
        ...prev,
        [escalationId]: mapDomainErrorMessage(
          error,
          RU.escalations.actionError,
        ),
      }));
      void escalationsQuery.refetch();
    } finally {
      if (mountedRef.current) {
        setActiveAction(null);
      }
    }
  };

  const handleClose = async (escalationId: string) => {
    if (activeAction !== null) {
      return;
    }
    clearCardError(escalationId);
    setActiveAction({ id: escalationId, type: "close" });
    try {
      await closeMutation.mutateAsync(escalationId);
    } catch (error) {
      if (!mountedRef.current) {
        return;
      }
      setCardErrors((prev) => ({
        ...prev,
        [escalationId]: mapDomainErrorMessage(
          error,
          RU.escalations.actionError,
        ),
      }));
      void escalationsQuery.refetch();
    } finally {
      if (mountedRef.current) {
        setActiveAction(null);
      }
    }
  };

  const handleOpenOrCreateConsultation = async (esc: EscalationDetail) => {
    if (activeAction !== null) {
      return;
    }
    clearCardError(esc.id);
    setActiveAction({ id: esc.id, type: "consult" });
    try {
      const created = await createConsultation.mutateAsync({
        patientId: esc.patient_id,
        escalationId: esc.id,
      });
      if (!mountedRef.current) {
        return;
      }
      navigate(
        `/consultations?patient_id=${encodeURIComponent(esc.patient_id)}&consultation_id=${encodeURIComponent(created.consultation.id)}`,
      );
    } catch (error) {
      if (!mountedRef.current) {
        return;
      }
      setCardErrors((prev) => ({
        ...prev,
        [esc.id]: mapDomainErrorMessage(
          error,
          RU.escalations.openConsultationError,
        ),
      }));
    } finally {
      if (mountedRef.current) {
        setActiveAction(null);
      }
    }
  };

  const filteredPatientName =
    items.find((item) => item.patient_id === patientIdParam)
      ?.patient_display_name ??
    filteredPatientQuery.data?.patient.display_name ??
    null;

  return (
    <div className="space-y-6">
      <PageHeader title={RU.routes.escalations.title} />

      {patientIdParam ? (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-accent-border bg-accent-soft/40 px-3.5 py-2.5 text-xs">
          <span className="text-ink-secondary">
            {RU.consultations.patientFilterLabel}:
          </span>
          <Badge variant="accent">
            {filteredPatientName ?? RU.escalations.patientPrefix}
          </Badge>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            onClick={() => setSearchParams({})}
          >
            <X className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{RU.consultations.resetPatientFilter}</span>
          </Button>
        </div>
      ) : null}

      <Card>
        <CardContent className="flex flex-col gap-4 py-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="min-w-0 flex-1">
            <Tabs
              ariaLabel={RU.escalations.tabsAriaLabel}
              value={statusTab}
              onChange={(next) => {
                setStatusTab(next);
                setCardErrors({});
              }}
              items={STATUS_TABS}
            />
          </div>
          <div className="flex w-full flex-col gap-1.5 sm:w-auto sm:shrink-0 sm:flex-row sm:items-center sm:gap-2.5">
            <label
              htmlFor={reasonSelectId}
              className="shrink-0 text-xs font-medium text-ink-secondary"
            >
              {RU.escalations.reasonFilterLabel}
            </label>
            <div className="w-full sm:w-64">
              <Select
                id={reasonSelectId}
                options={REASON_FILTER_OPTIONS}
                value={reasonFilter}
                onChange={(event) => {
                  const next = event.target.value;
                  if (isReasonFilterValue(next)) {
                    setReasonFilter(next);
                    setCardErrors({});
                  }
                }}
              />
            </div>
          </div>
        </CardContent>
      </Card>

      {escalationsQuery.isLoading ? (
        <LoadingState />
      ) : escalationsQuery.isError && !escalationsQuery.data ? (
        <ErrorState
          message={mapDomainErrorMessage(
            escalationsQuery.error,
            RU.escalations.loadError,
          )}
          onRetry={() => void escalationsQuery.refetch()}
        />
      ) : (
        <div className="space-y-4">
          {escalationsQuery.isError ? (
            <Alert variant="warning">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span>
                  {mapDomainErrorMessage(
                    escalationsQuery.error,
                    RU.escalations.loadError,
                  )}
                </span>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => void escalationsQuery.refetch()}
                >
                  {RU.common.retry}
                </Button>
              </div>
            </Alert>
          ) : null}

          {items.length === 0 ? (
            <EmptyState
              icon={ShieldAlert}
              title={RU.escalations.emptyTitle}
              description={RU.escalations.emptyDescription}
            />
          ) : (
            <div className="space-y-4">
              {items.map((esc) => {
                const triageBadge = getTriageBadge(esc.level);
                const statusBadge = getEscalationStatusBadge(esc.status);
                const contextEntries = getEscalationContextEntries(esc.context);
                const isAckingThis =
                  activeAction?.id === esc.id && activeAction.type === "ack";
                const isClosingThis =
                  activeAction?.id === esc.id && activeAction.type === "close";
                const isCreatingConsultThis =
                  activeAction?.id === esc.id &&
                  activeAction.type === "consult";
                const cardError = cardErrors[esc.id];
                const shortPatientId =
                  esc.patient_id.length > 8
                    ? `${esc.patient_id.slice(0, 8)}…`
                    : esc.patient_id;
                const patientHeading =
                  esc.patient_display_name ??
                  `${RU.escalations.patientPrefix} · ${shortPatientId}`;

                return (
                  <Card key={esc.id}>
                    <CardContent className="space-y-3 py-4">
                      <div className="flex flex-col gap-2.5 sm:flex-row sm:items-center sm:justify-between">
                        <div className="flex min-w-0 flex-wrap items-center gap-2">
                          <span
                            title={esc.patient_id}
                            className="break-words text-base font-semibold text-ink"
                          >
                            {patientHeading}
                          </span>
                          <Badge variant={triageBadge.variant}>
                            {triageBadge.label}
                          </Badge>
                          <Badge variant="neutral">
                            {getEscalationReasonLabel(esc.reason)}
                          </Badge>
                          <Badge variant={statusBadge.variant} className="shrink-0">
                            {statusBadge.label}
                          </Badge>
                        </div>
                        <div className="flex min-w-0 shrink-0 flex-wrap items-center gap-2 sm:justify-end">
                          <span className="text-xs tabular-nums text-ink-secondary">
                            {RU.escalations.createdAtPrefix}{" "}
                            {formatDateTime(esc.created_at)}
                          </span>
                          {esc.linked_consultation_id ? (
                            <Link
                              to={`/consultations?patient_id=${encodeURIComponent(esc.patient_id)}&consultation_id=${encodeURIComponent(esc.linked_consultation_id)}`}
                              className="inline-flex h-8 items-center justify-center gap-1.5 rounded-md border border-accent-border bg-accent-soft/50 px-3 text-xs font-medium text-accent shadow-xs transition-colors hover:bg-accent-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
                            >
                              <MessageSquare
                                className="h-3.5 w-3.5 shrink-0"
                                aria-hidden="true"
                              />
                              <span>{RU.escalations.openConsultation}</span>
                            </Link>
                          ) : (
                            <Button
                              type="button"
                              variant="secondary"
                              size="sm"
                              loading={isCreatingConsultThis}
                              disabled={activeAction !== null}
                              onClick={() =>
                                void handleOpenOrCreateConsultation(esc)
                              }
                            >
                              {!isCreatingConsultThis ? (
                                <MessageSquarePlus
                                  className="h-3.5 w-3.5 shrink-0"
                                  aria-hidden="true"
                                />
                              ) : null}
                              <span>
                                {isCreatingConsultThis
                                  ? RU.escalations.openingConsultation
                                  : RU.escalations.messagePatient}
                              </span>
                            </Button>
                          )}
                          <Link
                            to={`/patients/${encodeURIComponent(esc.patient_id)}`}
                            className="inline-flex h-8 items-center justify-center rounded-md border border-border-strong bg-surface px-3 text-xs font-medium text-ink shadow-xs transition-colors hover:bg-surface-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
                          >
                            {RU.escalations.openPatientCard}
                          </Link>
                        </div>
                      </div>

                      {contextEntries.length > 0 ? (
                        <div className="rounded-md border border-border bg-canvas px-3.5 py-2.5">
                          <p className="mb-1.5 text-xs font-medium text-ink-secondary">
                            {RU.escalations.contextHeading}
                          </p>
                          <dl className="grid grid-cols-1 gap-x-4 gap-y-1 text-xs sm:grid-cols-2">
                            {contextEntries.map((entry) => (
                              <div
                                key={entry.key}
                                className="flex flex-wrap items-baseline gap-1.5"
                              >
                                <dt className="text-ink-muted">
                                  {entry.label}:
                                </dt>
                                <dd className="break-words font-medium text-ink">
                                  {entry.value}
                                </dd>
                              </div>
                            ))}
                          </dl>
                        </div>
                      ) : null}

                      {esc.acked_at || esc.closed_at ? (
                        <div className="flex flex-wrap gap-4 text-xs tabular-nums text-ink-secondary">
                          {esc.acked_at ? (
                            <span>
                              {RU.escalations.ackedAtPrefix}{" "}
                              {formatDateTime(esc.acked_at)}
                            </span>
                          ) : null}
                          {esc.closed_at ? (
                            <span>
                              {RU.escalations.closedAtPrefix}{" "}
                              {formatDateTime(esc.closed_at)}
                            </span>
                          ) : null}
                        </div>
                      ) : null}

                      {cardError ? (
                        <Alert variant="error">{cardError}</Alert>
                      ) : null}
                    </CardContent>

                    {esc.status !== "closed" ? (
                      <CardFooter>
                        {esc.status === "open" ? (
                          <Button
                            type="button"
                            variant="primary"
                            size="sm"
                            loading={isAckingThis}
                            disabled={activeAction !== null}
                            onClick={() => void handleAck(esc.id)}
                          >
                            {!isAckingThis ? (
                              <Check
                                className="h-3.5 w-3.5 shrink-0"
                                aria-hidden="true"
                              />
                            ) : null}
                            <span>{RU.escalations.ackButton}</span>
                          </Button>
                        ) : null}
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          loading={isClosingThis}
                          disabled={activeAction !== null}
                          onClick={() => void handleClose(esc.id)}
                        >
                          {!isClosingThis ? (
                            <CheckCheck
                              className="h-3.5 w-3.5 shrink-0"
                              aria-hidden="true"
                            />
                          ) : null}
                          <span>{RU.escalations.closeButton}</span>
                        </Button>
                      </CardFooter>
                    ) : null}
                  </Card>
                );
              })}

              {escalationsQuery.hasNextPage ? (
                <div className="flex justify-center pt-2">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    loading={escalationsQuery.isFetchingNextPage}
                    onClick={() => void escalationsQuery.fetchNextPage()}
                  >
                    {escalationsQuery.isFetchingNextPage
                      ? RU.common.loadingMore
                      : RU.common.loadMore}
                  </Button>
                </div>
              ) : null}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
