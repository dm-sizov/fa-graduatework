import { Link } from "react-router-dom";
import {
  CheckCircle2,
  Link2,
  MessageSquare,
  MessageSquarePlus,
  Pause,
  Pencil,
  Play,
  SlidersHorizontal,
} from "lucide-react";

import { PageHeader } from "../components/clinical/PageHeader";
import { Badge, Button } from "../components/ui";
import type { PatientSummary, PlanSummaryResponse } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import { getPatientStatusBadge } from "../lib/clinical";

export interface PatientDetailHeaderProps {
  patient: PatientSummary | undefined;
  activePlan: PlanSummaryResponse | null;
  isWithdrawn: boolean;
  isCreatingConsultation: boolean;
  isTogglingPause: boolean;
  isCreatingInvite: boolean;
  onMessagePatient: () => void;
  onOpenEditModal: () => void;
  onTogglePause: () => void;
  onOpenCompleteDialog: () => void;
  onReissueInvite: () => void;
}

export function PatientDetailHeader({
  patient,
  activePlan,
  isWithdrawn,
  isCreatingConsultation,
  isTogglingPause,
  isCreatingInvite,
  onMessagePatient,
  onOpenEditModal,
  onTogglePause,
  onOpenCompleteDialog,
  onReissueInvite,
}: PatientDetailHeaderProps) {
  const statusBadge = patient ? getPatientStatusBadge(patient.status) : null;
  const isDeleted =
    Boolean(patient) &&
    isWithdrawn &&
    patient?.display_name === "Удалённый пациент";
  const telegramBadge = patient
    ? patient.status === "unreachable"
      ? {
          label: RU.patientDetail.telegramUnreachableBadge,
          variant: "contact_doctor" as const,
        }
      : patient.telegram_connected
        ? {
            label: RU.patientDetail.telegramConnectedBadge,
            variant: "ok" as const,
          }
        : {
            label: RU.patientDetail.telegramDisconnectedBadge,
            variant: "neutral" as const,
          }
    : null;
  const nonActivePlanBadge =
    activePlan && activePlan.status !== "active"
      ? activePlan.status === "paused"
        ? { label: RU.patientDetail.planPausedBadge, variant: "watch" as const }
        : {
            label: RU.patientDetail.planCompletedBadge,
            variant: "neutral" as const,
          }
      : null;

  return (
    <PageHeader
      backTo="/patients"
      backLabel={RU.patientDetail.backToPatients}
      title={patient?.display_name ?? RU.routes.patientDetail.title}
      actionsLayout="below"
      badges={
        patient ? (
          <>
            {statusBadge ? (
              <Badge variant={statusBadge.variant}>{statusBadge.label}</Badge>
            ) : null}
            {telegramBadge ? (
              <Badge variant={telegramBadge.variant}>
                {telegramBadge.label}
              </Badge>
            ) : null}
            {activePlan ? (
              <>
                <Badge variant="accent">
                  {RU.patientDetail.planVersionPrefix}
                  {activePlan.current_version_number ?? 1}
                </Badge>
                {nonActivePlanBadge ? (
                  <Badge variant={nonActivePlanBadge.variant}>
                    {nonActivePlanBadge.label}
                  </Badge>
                ) : null}
              </>
            ) : (
              <Badge variant="neutral">{RU.patientDetail.noPlanBadge}</Badge>
            )}
          </>
        ) : undefined
      }
      actions={
        patient ? (
          <>
            <Link
              to={`/consultations?patient_id=${encodeURIComponent(patient.id)}`}
              className="inline-flex h-8 items-center justify-center gap-1.5 rounded-md border border-border-strong bg-surface px-3 text-xs font-medium text-ink shadow-xs transition-colors hover:bg-surface-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
            >
              <MessageSquare
                className="h-3.5 w-3.5 shrink-0"
                aria-hidden="true"
              />
              <span>{RU.patientDetail.openConsultations}</span>
            </Link>

            {!isWithdrawn ? (
              <>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  loading={isCreatingConsultation}
                  onClick={onMessagePatient}
                >
                  {!isCreatingConsultation ? (
                    <MessageSquarePlus
                      className="h-3.5 w-3.5 shrink-0"
                      aria-hidden="true"
                    />
                  ) : null}
                  <span>{RU.patientDetail.messagePatient}</span>
                </Button>

                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={onOpenEditModal}
                >
                  <Pencil
                    className="h-3.5 w-3.5 shrink-0"
                    aria-hidden="true"
                  />
                  <span>{RU.patientDetail.editPatient}</span>
                </Button>

                <Link
                  to={`/patients/${encodeURIComponent(patient.id)}/plan`}
                  className="inline-flex h-8 items-center justify-center gap-1.5 rounded-md border border-transparent bg-accent px-3 text-xs font-medium text-white shadow-xs transition-colors hover:bg-accent-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
                >
                  <SlidersHorizontal
                    className="h-3.5 w-3.5 shrink-0"
                    aria-hidden="true"
                  />
                  <span>
                    {activePlan
                      ? RU.patientDetail.editPlan
                      : RU.patientDetail.createPlan}
                  </span>
                </Link>

                {activePlan && activePlan.status !== "completed" ? (
                  <>
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      loading={isTogglingPause}
                      onClick={onTogglePause}
                    >
                      {!isTogglingPause ? (
                        activePlan.status === "paused" ? (
                          <Play
                            className="h-3.5 w-3.5 shrink-0"
                            aria-hidden="true"
                          />
                        ) : (
                          <Pause
                            className="h-3.5 w-3.5 shrink-0"
                            aria-hidden="true"
                          />
                        )
                      ) : null}
                      <span>
                        {activePlan.status === "paused"
                          ? RU.patientDetail.resumePlan
                          : RU.patientDetail.pausePlan}
                      </span>
                    </Button>

                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={onOpenCompleteDialog}
                    >
                      <CheckCircle2
                        className="h-3.5 w-3.5 shrink-0"
                        aria-hidden="true"
                      />
                      <span>{RU.patientDetail.completePlan}</span>
                    </Button>
                  </>
                ) : null}
              </>
            ) : null}

            {!isDeleted ? (
              <Button
                type="button"
                variant="secondary"
                size="sm"
                loading={isCreatingInvite}
                onClick={onReissueInvite}
              >
                {!isCreatingInvite ? (
                  <Link2
                    className="h-3.5 w-3.5 shrink-0"
                    aria-hidden="true"
                  />
                ) : null}
                <span>{RU.patientDetail.reissueInvite}</span>
              </Button>
            ) : null}
          </>
        ) : undefined
      }
    />
  );
}
