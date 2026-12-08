import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { MetricTrendCard } from "../components/clinical/MetricTrendCard";
import { ErrorState, LoadingState } from "../components/clinical/StateViews";
import { Alert } from "../components/ui";
import { useCreateDoctorConsultation } from "../hooks/useClinicalWork";
import {
  useCompletePlan,
  useCreatePatientInvite,
  usePatientDetail,
  usePatientMetrics,
  usePatientTriageInfinite,
  useTogglePlanPause,
  type InviteResponse,
  type TriageSessionDetail,
} from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import { mapDomainErrorMessage } from "../lib/clinical";
import { EditPatientModal } from "./EditPatientModal";
import { PatientDetailDialogs } from "./PatientDetailDialogs";
import { PatientDetailHeader } from "./PatientDetailHeader";
import { PatientHistorySections } from "./PatientHistorySections";
import { PatientKpiAndDoseSection } from "./PatientKpiAndDoseSection";
import { PatientLlmSummaryPanel } from "./PatientLlmSummaryPanel";

export function PatientDetailPage() {
  const { id } = useParams();
  const navigate = useNavigate();
  const patientId = id ?? "";

  const [selectedMetricKey, setSelectedMetricKey] = useState("");
  const [pauseError, setPauseError] = useState<string | null>(null);
  const [completeDialogOpen, setCompleteDialogOpen] = useState(false);
  const [completeError, setCompleteError] = useState<string | null>(null);
  const [messageError, setMessageError] = useState<string | null>(null);
  const [editModalOpen, setEditModalOpen] = useState(false);
  const [inviteDialogOpen, setInviteDialogOpen] = useState(false);
  const [issuedInvite, setIssuedInvite] = useState<InviteResponse | null>(null);
  const [inviteError, setInviteError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const activePatientIdRef = useRef(patientId);
  activePatientIdRef.current = patientId;
  const pauseEpochRef = useRef(0);
  const completeEpochRef = useRef(0);
  const messageEpochRef = useRef(0);
  const inviteEpochRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    pauseEpochRef.current += 1;
    completeEpochRef.current += 1;
    messageEpochRef.current += 1;
    inviteEpochRef.current += 1;
    setSelectedMetricKey("");
    setPauseError(null);
    setCompleteDialogOpen(false);
    setCompleteError(null);
    setMessageError(null);
    setEditModalOpen(false);
    setInviteDialogOpen(false);
    setIssuedInvite(null);
    setInviteError(null);
  }, [patientId]);

  const detailQuery = usePatientDetail(id);
  const metricsQuery = usePatientMetrics(
    id,
    selectedMetricKey.length > 0 ? selectedMetricKey : null,
    30,
  );
  const triageQuery = usePatientTriageInfinite(id);
  const togglePause = useTogglePlanPause(patientId);
  const completePlan = useCompletePlan(patientId);
  const createConsultation = useCreateDoctorConsultation();
  const createInvite = useCreatePatientInvite(patientId);

  const detail = detailQuery.data;
  const patient = detail?.patient;
  const activePlan = detail?.active_plan ?? null;
  const isWithdrawn = patient?.status === "withdrawn";

  const handleTogglePause = async () => {
    if (!activePlan || togglePause.isPending) {
      return;
    }
    const targetPatientId = patientId;
    const epoch = ++pauseEpochRef.current;

    setPauseError(null);
    const shouldPause = activePlan.status !== "paused";
    try {
      await togglePause.mutateAsync(shouldPause);
    } catch (error) {
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        pauseEpochRef.current !== epoch
      ) {
        return;
      }
      setPauseError(
        mapDomainErrorMessage(error, RU.patientDetail.pauseError),
      );
    }
  };

  const handleCompletePlan = async () => {
    if (!activePlan || completePlan.isPending) {
      return;
    }
    const targetPatientId = patientId;
    const epoch = ++completeEpochRef.current;

    setCompleteError(null);
    try {
      await completePlan.mutateAsync();
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        completeEpochRef.current !== epoch
      ) {
        return;
      }
      setCompleteDialogOpen(false);
    } catch (error) {
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        completeEpochRef.current !== epoch
      ) {
        return;
      }
      setCompleteError(
        mapDomainErrorMessage(error, RU.patientDetail.completePlanError),
      );
    }
  };

  const handleMessagePatient = async () => {
    if (!patient || isWithdrawn || createConsultation.isPending) {
      return;
    }
    const targetPatientId = patient.id;
    const epoch = ++messageEpochRef.current;

    setMessageError(null);
    try {
      const created = await createConsultation.mutateAsync({
        patientId: targetPatientId,
      });
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        messageEpochRef.current !== epoch
      ) {
        return;
      }
      navigate(
        `/consultations?patient_id=${encodeURIComponent(targetPatientId)}&consultation_id=${encodeURIComponent(created.consultation.id)}`,
      );
    } catch (error) {
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        messageEpochRef.current !== epoch
      ) {
        return;
      }
      setMessageError(
        mapDomainErrorMessage(error, RU.patientDetail.messagePatientError),
      );
    }
  };

  const handleReissueInvite = async () => {
    if (!patientId || createInvite.isPending) {
      return;
    }
    const targetPatientId = patientId;
    const epoch = ++inviteEpochRef.current;

    setInviteError(null);
    try {
      const invite = await createInvite.mutateAsync();
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        inviteEpochRef.current !== epoch
      ) {
        return;
      }
      setIssuedInvite(invite);
      setInviteDialogOpen(true);
    } catch (error) {
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        inviteEpochRef.current !== epoch
      ) {
        return;
      }
      setInviteError(
        mapDomainErrorMessage(error, RU.patientDetail.reissueInviteError),
      );
    }
  };

  const rawTriageItems: TriageSessionDetail[] =
    triageQuery.data?.pages.flatMap((page) => page.items) ??
    detail?.recent_triage ??
    [];
  const triageItems = [...rawTriageItems].sort((a, b) => {
    const diff = Date.parse(b.created_at) - Date.parse(a.created_at);
    return Number.isFinite(diff)
      ? diff
      : b.created_at.localeCompare(a.created_at);
  });

  return (
    <div className="min-w-0 max-w-full space-y-6">
      <PatientDetailHeader
        patient={patient}
        activePlan={activePlan}
        isWithdrawn={isWithdrawn}
        isCreatingConsultation={createConsultation.isPending}
        isTogglingPause={togglePause.isPending}
        isCreatingInvite={createInvite.isPending}
        onMessagePatient={() => void handleMessagePatient()}
        onOpenEditModal={() => setEditModalOpen(true)}
        onTogglePause={() => void handleTogglePause()}
        onOpenCompleteDialog={() => {
          setCompleteError(null);
          setCompleteDialogOpen(true);
        }}
        onReissueInvite={() => void handleReissueInvite()}
      />

      {pauseError ? <Alert variant="error">{pauseError}</Alert> : null}
      {messageError ? <Alert variant="error">{messageError}</Alert> : null}
      {inviteError ? <Alert variant="error">{inviteError}</Alert> : null}

      {detailQuery.isLoading ? (
        <LoadingState />
      ) : detailQuery.isError || !detail || !patient ? (
        <ErrorState
          message={mapDomainErrorMessage(
            detailQuery.error,
            RU.patientDetail.loadError,
          )}
          onRetry={() => void detailQuery.refetch()}
        />
      ) : (
        <div className="min-w-0 max-w-full space-y-6">
          <PatientKpiAndDoseSection detail={detail}>
            <MetricTrendCard
              definitions={metricsQuery.data?.definitions ?? []}
              entries={metricsQuery.data?.entries ?? detail.recent_metrics}
              selectedMetricKey={selectedMetricKey}
              onSelectMetricKey={setSelectedMetricKey}
              isLoading={metricsQuery.isLoading}
              isError={metricsQuery.isError}
              error={metricsQuery.error}
              onRetry={() => void metricsQuery.refetch()}
            />

            <PatientLlmSummaryPanel
              key={patient.id}
              patientId={patient.id}
              patientStatus={patient.status}
            />
          </PatientKpiAndDoseSection>

          <PatientHistorySections
            key={patient.id}
            recentCheckins={detail.recent_checkins}
            triageItems={triageItems}
            triageFallbackCount={detail.recent_triage.length}
            isTriageLoading={triageQuery.isLoading}
            isTriageError={triageQuery.isError}
            triageError={triageQuery.error}
            hasNextTriagePage={Boolean(triageQuery.hasNextPage)}
            isFetchingNextTriagePage={triageQuery.isFetchingNextPage}
            onRetryTriage={() => void triageQuery.refetch()}
            onFetchNextTriagePage={() => void triageQuery.fetchNextPage()}
          />
        </div>
      )}

      {patient ? (
        <EditPatientModal
          open={editModalOpen}
          patient={patient}
          onClose={() => setEditModalOpen(false)}
        />
      ) : null}

      <PatientDetailDialogs
        completeDialogOpen={completeDialogOpen}
        completeError={completeError}
        isCompletingPlan={completePlan.isPending}
        onCloseCompleteDialog={() => setCompleteDialogOpen(false)}
        onConfirmCompletePlan={() => void handleCompletePlan()}
        inviteDialogOpen={inviteDialogOpen}
        issuedInvite={issuedInvite}
        onCloseInviteDialog={() => setInviteDialogOpen(false)}
      />
    </div>
  );
}
