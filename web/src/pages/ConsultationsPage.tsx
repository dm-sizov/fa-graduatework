import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  CheckCircle2,
  MessageSquare,
  MessageSquarePlus,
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
  CardHeader,
  Dialog,
  Select,
  Tabs,
  type SelectOption,
  type TabItem,
} from "../components/ui";
import {
  useConsultationDetail,
  useConsultationsInfinite,
  useCreateDoctorConsultation,
  type ConsultationFilterKey,
  type ConsultationSummary,
} from "../hooks/useClinicalWork";
import { usePatientDetail } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  formatDateTime,
  getConsultationOutcomeLabel,
  getConsultationSourceLabel,
  getConsultationStatusBadge,
  mapDomainErrorMessage,
} from "../lib/clinical";
import { CloseConsultationModal } from "./CloseConsultationModal";
import { ConsultationMessageBubble } from "./ConsultationMessageBubble";
import { ConsultationReplyComposer } from "./ConsultationReplyComposer";

type MainConsultationTab = "open" | "closed";
type OpenSubFilterValue = "allOpen" | "queued" | "in_progress" | "answered";

const MAIN_TABS: ReadonlyArray<TabItem<MainConsultationTab>> = [
  { value: "open", label: RU.consultationStatus.open },
  { value: "closed", label: RU.consultationStatus.closed },
];

const OPEN_SUBFILTER_OPTIONS: ReadonlyArray<SelectOption> = [
  { value: "allOpen", label: RU.consultationStatus.allOpen },
  { value: "queued", label: RU.consultationStatus.queued },
  { value: "in_progress", label: RU.consultationStatus.in_progress },
  { value: "answered", label: RU.consultationStatus.answered },
];

function isOpenSubFilterValue(value: string): value is OpenSubFilterValue {
  return (
    value === "allOpen" ||
    value === "queued" ||
    value === "in_progress" ||
    value === "answered"
  );
}

export function ConsultationsPage() {
  const { consultationId: routeConsultationId } = useParams<{
    consultationId?: string;
  }>();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const patientIdParamRaw = searchParams.get("patient_id");
  const patientIdParam =
    patientIdParamRaw && patientIdParamRaw.trim().length > 0
      ? patientIdParamRaw.trim()
      : null;
  const consultationIdParamRaw =
    routeConsultationId ?? searchParams.get("consultation_id");
  const consultationIdParam =
    consultationIdParamRaw && consultationIdParamRaw.trim().length > 0
      ? consultationIdParamRaw.trim()
      : null;

  const [mainTab, setMainTab] = useState<MainConsultationTab>("open");
  const [openSubFilter, setOpenSubFilter] =
    useState<OpenSubFilterValue>("allOpen");
  const [selectedId, setSelectedId] = useState<string | null>(
    consultationIdParam,
  );
  const [closeModalOpen, setCloseModalOpen] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [lightboxImage, setLightboxImage] = useState<{
    src: string;
    alt: string;
  } | null>(null);
  const [failedAttachmentIds, setFailedAttachmentIds] = useState<Set<string>>(
    () => new Set(),
  );
  const autoSwitchedForIdRef = useRef<string | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    if (consultationIdParam !== null) {
      setSelectedId(consultationIdParam);
    } else {
      setSelectedId(null);
    }
  }, [patientIdParam, consultationIdParam]);

  useEffect(() => {
    setCreateError(null);
  }, [patientIdParam]);

  const filterKey: ConsultationFilterKey =
    mainTab === "closed"
      ? "closed"
      : openSubFilter === "allOpen"
        ? "open"
        : openSubFilter;

  const listQuery = useConsultationsInfinite(filterKey, patientIdParam);
  const filteredPatientQuery = usePatientDetail(patientIdParam ?? undefined);
  const createConsultation = useCreateDoctorConsultation();
  const visibleItems: ConsultationSummary[] =
    listQuery.data?.pages.flatMap((page) => page.items) ?? [];

  const firstVisibleId = visibleItems[0]?.id ?? null;

  useEffect(() => {
    if (
      selectedId === null &&
      consultationIdParam === null &&
      firstVisibleId !== null
    ) {
      setSelectedId(firstVisibleId);
    }
  }, [selectedId, consultationIdParam, firstVisibleId]);

  useEffect(() => {
    setCloseModalOpen(false);
    setLightboxImage(null);
    setFailedAttachmentIds(new Set());
  }, [selectedId]);

  const detailQuery = useConsultationDetail(selectedId);
  const detail = detailQuery.data ?? null;
  const activeConsultation = detail?.consultation ?? null;

  useEffect(() => {
    if (
      consultationIdParam &&
      activeConsultation &&
      activeConsultation.id === consultationIdParam &&
      activeConsultation.status === "closed" &&
      mainTab !== "closed" &&
      autoSwitchedForIdRef.current !== consultationIdParam
    ) {
      autoSwitchedForIdRef.current = consultationIdParam;
      setMainTab("closed");
    }
  }, [consultationIdParam, activeConsultation, mainTab]);

  const filteredPatientName =
    visibleItems.find((item) => item.patient_id === patientIdParam)
      ?.patient_display_name ??
    (activeConsultation && activeConsultation.patient_id === patientIdParam
      ? activeConsultation.patient_display_name
      : null) ??
    filteredPatientQuery.data?.patient.display_name ??
    null;

  const clearRouteConsultationSelection = (preservePatientId: boolean) => {
    if (routeConsultationId) {
      const nextUrl =
        preservePatientId && patientIdParam !== null
          ? `/consultations?patient_id=${encodeURIComponent(patientIdParam)}`
          : "/consultations";
      navigate(nextUrl);
      return;
    }
    if (consultationIdParam !== null) {
      if (preservePatientId && patientIdParam !== null) {
        setSearchParams({ patient_id: patientIdParam });
      } else {
        setSearchParams({});
      }
    }
  };

  const handleResetPatientFilter = () => {
    setSelectedId(null);
    setCreateError(null);
    if (routeConsultationId) {
      navigate("/consultations");
    } else {
      setSearchParams({});
    }
  };

  const handleCreateForFilteredPatient = async () => {
    if (!patientIdParam || createConsultation.isPending) {
      return;
    }
    setCreateError(null);
    try {
      const created = await createConsultation.mutateAsync({
        patientId: patientIdParam,
      });
      if (!mountedRef.current) {
        return;
      }
      setMainTab("open");
      setOpenSubFilter("allOpen");
      setSelectedId(created.consultation.id);
      setSearchParams({
        patient_id: patientIdParam,
        consultation_id: created.consultation.id,
      });
    } catch (error) {
      if (!mountedRef.current) {
        return;
      }
      setCreateError(
        mapDomainErrorMessage(error, RU.consultations.createConsultationError),
      );
    }
  };

  const handleMainTabChange = (nextTab: MainConsultationTab) => {
    setMainTab(nextTab);
    setSelectedId(null);
    clearRouteConsultationSelection(true);
  };

  const handleSubFilterChange = (nextValue: string) => {
    if (!isOpenSubFilterValue(nextValue)) {
      return;
    }
    setOpenSubFilter(nextValue);
    setSelectedId(null);
    clearRouteConsultationSelection(true);
  };

  const handleAttachmentError = (attachmentId: string) => {
    setFailedAttachmentIds((prev) => {
      if (prev.has(attachmentId)) {
        return prev;
      }
      const next = new Set(prev);
      next.add(attachmentId);
      return next;
    });
  };

  const activeStatusBadge = activeConsultation
    ? getConsultationStatusBadge(activeConsultation.status)
    : null;

  return (
    <div className="space-y-6">
      <PageHeader
        title={RU.routes.consultations.title}
        actions={
          patientIdParam ? (
            <Button
              type="button"
              variant="primary"
              size="sm"
              loading={createConsultation.isPending}
              onClick={() => void handleCreateForFilteredPatient()}
            >
              {!createConsultation.isPending ? (
                <MessageSquarePlus
                  className="h-3.5 w-3.5 shrink-0"
                  aria-hidden="true"
                />
              ) : null}
              <span>{RU.consultations.messagePatientButton}</span>
            </Button>
          ) : undefined
        }
      />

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
            onClick={handleResetPatientFilter}
          >
            <X className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{RU.consultations.resetPatientFilter}</span>
          </Button>
        </div>
      ) : null}

      {createError ? <Alert variant="error">{createError}</Alert> : null}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <section className="min-w-0 space-y-4 lg:col-span-4">
          <Card>
            <CardContent className="space-y-4 py-4">
              <Tabs
                ariaLabel={RU.consultations.tabsAriaLabel}
                value={mainTab}
                onChange={handleMainTabChange}
                items={MAIN_TABS}
              />

              {mainTab === "open" ? (
                <Select
                  label={RU.consultations.subFilterLabel}
                  options={OPEN_SUBFILTER_OPTIONS}
                  value={openSubFilter}
                  onChange={(event) => handleSubFilterChange(event.target.value)}
                />
              ) : null}
            </CardContent>
          </Card>

          {listQuery.isLoading ? (
            <LoadingState />
          ) : listQuery.isError && !listQuery.data ? (
            <ErrorState
              message={mapDomainErrorMessage(
                listQuery.error,
                RU.consultations.loadError,
              )}
              onRetry={() => void listQuery.refetch()}
            />
          ) : (
            <div className="space-y-3">
              {listQuery.isError ? (
                <Alert variant="warning">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span>
                      {mapDomainErrorMessage(
                        listQuery.error,
                        RU.consultations.loadError,
                      )}
                    </span>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => void listQuery.refetch()}
                    >
                      {RU.common.retry}
                    </Button>
                  </div>
                </Alert>
              ) : null}

              {visibleItems.length === 0 ? (
                <EmptyState
                  icon={MessageSquare}
                  title={RU.consultations.emptyInboxTitle}
                  description={
                    patientIdParam
                      ? RU.consultations.emptyFilteredDescription
                      : RU.consultations.emptyInboxDescription
                  }
                  action={
                    patientIdParam ? (
                      <div className="flex flex-wrap justify-center gap-2">
                        <Button
                          type="button"
                          variant="primary"
                          size="sm"
                          loading={createConsultation.isPending}
                          onClick={() => void handleCreateForFilteredPatient()}
                        >
                          {RU.consultations.messagePatientButton}
                        </Button>
                        <Button
                          type="button"
                          variant="secondary"
                          size="sm"
                          onClick={handleResetPatientFilter}
                        >
                          {RU.consultations.resetPatientFilter}
                        </Button>
                      </div>
                    ) : undefined
                  }
                />
              ) : (
                <div className="space-y-2.5">
                  {visibleItems.map((item) => {
                    const isSelected = item.id === selectedId;
                    const badge = getConsultationStatusBadge(item.status);
                    return (
                      <button
                        key={item.id}
                        type="button"
                        onClick={() => {
                          setSelectedId(item.id);
                          if (routeConsultationId) {
                            const nextPath =
                              patientIdParam !== null
                                ? `/consultations/${encodeURIComponent(item.id)}?patient_id=${encodeURIComponent(patientIdParam)}`
                                : `/consultations/${encodeURIComponent(item.id)}`;
                            navigate(nextPath, { replace: true });
                          } else if (consultationIdParam !== null) {
                            const nextParams: Record<string, string> = {
                              consultation_id: item.id,
                            };
                            if (patientIdParam !== null) {
                              nextParams.patient_id = patientIdParam;
                            }
                            setSearchParams(nextParams, { replace: true });
                          }
                        }}
                        aria-pressed={isSelected}
                        className={`w-full rounded-lg border p-3.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 ${
                          isSelected
                            ? "border-accent bg-accent-soft/40 shadow-xs"
                            : "border-border bg-surface hover:border-border-strong hover:bg-surface-subtle/50"
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <span className="min-w-0 truncate text-sm font-semibold text-ink">
                            {item.patient_display_name ?? item.patient_id}
                          </span>
                          <Badge
                            variant={badge.variant}
                            className="shrink-0 whitespace-nowrap"
                          >
                            {badge.label}
                          </Badge>
                        </div>
                        <p className="mt-1 text-xs text-ink-secondary">
                          {getConsultationSourceLabel(item.source)}
                        </p>
                        <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs tabular-nums text-ink-muted">
                          <span>{formatDateTime(item.created_at)}</span>
                          {item.sla_deadline_at && item.status !== "closed" ? (
                            <span className="text-clinical-watch-text">
                              {RU.consultations.slaPrefix}{" "}
                              {formatDateTime(item.sla_deadline_at)}
                            </span>
                          ) : null}
                        </div>
                      </button>
                    );
                  })}
                </div>
              )}

              {listQuery.hasNextPage ? (
                <div className="pt-1">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    loading={listQuery.isFetchingNextPage}
                    onClick={() => void listQuery.fetchNextPage()}
                    className="w-full"
                  >
                    {listQuery.isFetchingNextPage
                      ? RU.common.loadingMore
                      : RU.common.loadMore}
                  </Button>
                </div>
              ) : null}
            </div>
          )}
        </section>

        <section className="min-w-0 lg:col-span-8">
          {!selectedId ? (
            <EmptyState
              icon={MessageSquare}
              title={RU.consultations.selectPromptTitle}
              description={RU.consultations.selectPromptDescription}
            />
          ) : detailQuery.isLoading ? (
            <LoadingState />
          ) : !detail || !activeConsultation ? (
            <ErrorState
              message={mapDomainErrorMessage(
                detailQuery.error,
                RU.consultations.detailLoadError,
              )}
              onRetry={() => void detailQuery.refetch()}
            />
          ) : (
            <Card>
              <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="min-w-0 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <Link
                      to={`/patients/${encodeURIComponent(activeConsultation.patient_id)}`}
                      className="break-words text-base font-semibold text-ink transition-colors hover:text-accent"
                    >
                      {activeConsultation.patient_display_name ??
                        activeConsultation.patient_id}
                    </Link>
                    {activeStatusBadge ? (
                      <Badge
                        variant={activeStatusBadge.variant}
                        className="shrink-0 whitespace-nowrap"
                      >
                        {activeStatusBadge.label}
                      </Badge>
                    ) : null}
                    {activeConsultation.outcome ? (
                      <Badge variant="ok">
                        {getConsultationOutcomeLabel(activeConsultation.outcome)}
                      </Badge>
                    ) : null}
                  </div>
                  <p className="text-xs text-ink-secondary">
                    {getConsultationSourceLabel(activeConsultation.source)}
                    {" · "}
                    <span className="tabular-nums">
                      {formatDateTime(activeConsultation.created_at)}
                    </span>
                  </p>
                </div>

                <div className="flex min-w-0 flex-wrap items-center gap-2 sm:justify-end">
                  <Link
                    to={`/patients/${encodeURIComponent(activeConsultation.patient_id)}`}
                    className="inline-flex h-8 items-center justify-center rounded-md border border-border-strong bg-surface px-3 text-xs font-medium text-ink shadow-xs transition-colors hover:bg-surface-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
                  >
                    {RU.consultations.openPatientCard}
                  </Link>
                  {activeConsultation.status !== "closed" ? (
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => setCloseModalOpen(true)}
                    >
                      <CheckCircle2
                        className="h-3.5 w-3.5 shrink-0"
                        aria-hidden="true"
                      />
                      <span>{RU.consultations.closeButton}</span>
                    </Button>
                  ) : null}
                </div>
              </CardHeader>

              <CardContent className="space-y-4">
                {detailQuery.isError ? (
                  <Alert variant="warning">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>
                        {mapDomainErrorMessage(
                          detailQuery.error,
                          RU.consultations.detailLoadError,
                        )}
                      </span>
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={() => void detailQuery.refetch()}
                      >
                        {RU.common.retry}
                      </Button>
                    </div>
                  </Alert>
                ) : null}

                {detail.messages.length === 0 ? (
                  <p className="rounded-md border border-border bg-canvas px-4 py-6 text-center text-sm text-ink-secondary">
                    {RU.consultations.messagesEmpty}
                  </p>
                ) : (
                  <div className="space-y-3 lg:max-h-[400px] lg:overflow-y-auto lg:pr-1">
                    {detail.messages.map((message) => (
                      <ConsultationMessageBubble
                        key={message.id}
                        consultationId={activeConsultation.id}
                        message={message}
                        failedAttachmentIds={failedAttachmentIds}
                        onAttachmentError={handleAttachmentError}
                        onOpenLightbox={(src, alt) =>
                          setLightboxImage({ src, alt })
                        }
                      />
                    ))}
                  </div>
                )}

                {activeConsultation.status === "closed" ? (
                  <Alert variant="info">{RU.consultations.closedNotice}</Alert>
                ) : (
                  <ConsultationReplyComposer
                    key={activeConsultation.id}
                    consultationId={activeConsultation.id}
                    latestDraft={detail.latest_draft}
                  />
                )}
              </CardContent>
            </Card>
          )}
        </section>
      </div>

      {activeConsultation ? (
        <CloseConsultationModal
          open={closeModalOpen}
          consultationId={activeConsultation.id}
          onClose={() => setCloseModalOpen(false)}
        />
      ) : null}

      <Dialog
        open={lightboxImage !== null}
        onClose={() => setLightboxImage(null)}
        title={RU.consultations.lightboxTitle}
        maxWidth="lg"
      >
        {lightboxImage ? (
          <div className="flex justify-center">
            <img
              src={lightboxImage.src}
              alt={lightboxImage.alt}
              className="max-h-[75dvh] w-auto rounded-md object-contain"
            />
          </div>
        ) : null}
      </Dialog>
    </div>
  );
}
