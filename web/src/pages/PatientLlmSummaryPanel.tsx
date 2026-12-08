import { useEffect, useRef, useState } from "react";
import { FileText, Loader2 } from "lucide-react";

import { useAuth } from "../api/auth";
import {
  Alert,
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../components/ui";
import {
  useLlmArtifactPolling,
  useRequestLlmSummary,
} from "../hooks/useClinicalWork";
import type { PatientStatus } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import {
  mapDomainErrorMessage,
  stripLlmDisclaimerPrefix,
} from "../lib/clinical";

export interface PatientLlmSummaryPanelProps {
  patientId: string;
  patientStatus: PatientStatus;
  pollIntervalMs?: number;
}

export function PatientLlmSummaryPanel({
  patientId,
  patientStatus,
  pollIntervalMs = 1500,
}: PatientLlmSummaryPanelProps) {
  const { doctor } = useAuth();
  const requestSummary = useRequestLlmSummary();
  const [artifactId, setArtifactId] = useState<string | null>(null);
  const [requestError, setRequestError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const activePatientIdRef = useRef(patientId);
  activePatientIdRef.current = patientId;
  const requestEpochRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    requestEpochRef.current += 1;
    setArtifactId(null);
    setRequestError(null);
  }, [patientId]);

  const { artifact, isPolling, isTimeout, error: pollError } =
    useLlmArtifactPolling({
      artifactId,
      intervalMs: pollIntervalMs,
    });

  const isWithdrawn = patientStatus === "withdrawn";
  const isGlobalEnabled = Boolean(doctor?.global_llm_enabled);
  const isDoctorEnabled = Boolean(doctor?.llm_enabled);
  const canUseLlm = !isWithdrawn && isGlobalEnabled && isDoctorEnabled;

  let disabledReason: string | null = null;
  if (isWithdrawn) {
    disabledReason = RU.llm.disabledWithdrawn;
  } else if (!isGlobalEnabled) {
    disabledReason = RU.llm.disabledGlobal;
  } else if (!isDoctorEnabled) {
    disabledReason = RU.llm.disabledDoctor;
  }

  const isBusy = requestSummary.isPending || isPolling;

  const handleGenerate = async () => {
    if (!canUseLlm || isBusy) {
      return;
    }
    const targetPatientId = patientId;
    const epoch = ++requestEpochRef.current;

    setRequestError(null);
    setArtifactId(null);

    try {
      const queued = await requestSummary.mutateAsync(targetPatientId);
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        requestEpochRef.current !== epoch
      ) {
        return;
      }
      setArtifactId(queued.artifact_id);
    } catch (error) {
      if (
        !mountedRef.current ||
        activePatientIdRef.current !== targetPatientId ||
        requestEpochRef.current !== epoch
      ) {
        return;
      }
      setRequestError(
        mapDomainErrorMessage(error, RU.patientDetail.llmRequestError),
      );
    }
  };

  const failureMessage = requestError
    ? requestError
    : isTimeout
      ? RU.llm.timeout
      : pollError
        ? mapDomainErrorMessage(pollError, RU.llm.failed)
        : artifact?.status === "failed"
          ? RU.llm.failed
          : null;

  return (
    <Card>
      <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <CardTitle>{RU.patientDetail.llmSectionTitle}</CardTitle>
          <CardDescription>
            {RU.patientDetail.llmSectionDescription}
          </CardDescription>
        </div>
        <Button
          type="button"
          variant="secondary"
          size="sm"
          disabled={!canUseLlm || isBusy}
          loading={isBusy}
          onClick={() => void handleGenerate()}
          className="shrink-0"
        >
          {!isBusy ? (
            <FileText className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          ) : null}
          <span>{RU.patientDetail.llmButton}</span>
        </Button>
      </CardHeader>

      <CardContent className="space-y-3">
        {disabledReason ? (
          <Alert variant="info">{disabledReason}</Alert>
        ) : null}

        {isBusy ? (
          <div className="flex items-center gap-2.5 rounded-md border border-border bg-canvas px-3.5 py-3 text-sm text-ink-secondary">
            <Loader2
              className="h-4 w-4 animate-spin text-accent"
              aria-hidden="true"
            />
            <span>{RU.llm.generating}</span>
          </div>
        ) : null}

        {!isBusy && artifact?.status === "ready" && artifact.content ? (
          <div className="space-y-3 rounded-md border border-accent-border bg-accent-soft/40 p-4">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="accent">{RU.llm.aiPreparedBadge}</Badge>
              <span className="text-xs text-ink-secondary">
                {RU.llm.summaryDisclaimer}
              </span>
            </div>
            <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink">
              {stripLlmDisclaimerPrefix(artifact.content) || artifact.content}
            </p>
          </div>
        ) : null}

        {!isBusy && artifact?.status === "blocked_by_gate" ? (
          <Alert variant="warning">{RU.llm.blockedByGate}</Alert>
        ) : null}

        {!isBusy && artifact?.status === "validator_fallback" ? (
          <div className="space-y-2.5">
            <Alert variant="warning">{RU.llm.validatorFallback}</Alert>
            {artifact.content ? (
              <div className="rounded-md border border-border bg-canvas p-3.5">
                <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink">
                  {stripLlmDisclaimerPrefix(artifact.content) ||
                    artifact.content}
                </p>
              </div>
            ) : null}
          </div>
        ) : null}

        {!isBusy && failureMessage ? (
          <div className="space-y-2.5">
            <Alert variant="error">{failureMessage}</Alert>
            {canUseLlm ? (
              <div>
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => void handleGenerate()}
                >
                  {RU.common.retry}
                </Button>
              </div>
            ) : null}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
