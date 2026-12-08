import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { isApiError } from "../api/client";
import {
  Alert,
  Button,
  Dialog,
  Select,
  type SelectOption,
} from "../components/ui";
import { queryKeys } from "../hooks/queryKeys";
import {
  useCloseConsultation,
  type ConsultationOutcome,
} from "../hooks/useClinicalWork";
import { RU } from "../i18n/ru";
import { mapDomainErrorMessage } from "../lib/clinical";

export interface CloseConsultationModalProps {
  open: boolean;
  consultationId: string;
  onClose: () => void;
}

const OUTCOME_OPTIONS: ReadonlyArray<SelectOption> = [
  { value: "remote_resolved", label: RU.consultationOutcome.remote_resolved },
  { value: "plan_changed", label: RU.consultationOutcome.plan_changed },
  { value: "visit_required", label: RU.consultationOutcome.visit_required },
];

function isConsultationOutcome(value: string): value is ConsultationOutcome {
  return (
    value === "remote_resolved" ||
    value === "plan_changed" ||
    value === "visit_required"
  );
}

export function CloseConsultationModal({
  open,
  consultationId,
  onClose,
}: CloseConsultationModalProps) {
  const noteId = useId();
  const queryClient = useQueryClient();
  const closeMutation = useCloseConsultation(consultationId);

  const [outcome, setOutcome] =
    useState<ConsultationOutcome>("remote_resolved");
  const [closingNote, setClosingNote] = useState("");
  const [submitError, setSubmitError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const modalEpochRef = useRef(0);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      modalEpochRef.current += 1;
    };
  }, []);

  useEffect(() => {
    modalEpochRef.current += 1;
    if (!open) {
      return;
    }
    setOutcome("remote_resolved");
    setClosingNote("");
    setSubmitError(null);
  }, [open, consultationId]);

  const handleSafeClose = () => {
    if (!closeMutation.isPending) {
      onClose();
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (closeMutation.isPending) {
      return;
    }

    const epoch = modalEpochRef.current;
    const targetConsultationId = consultationId;
    setSubmitError(null);
    const trimmedNote = closingNote.trim();

    try {
      await closeMutation.mutateAsync({
        outcome,
        closing_note: trimmedNote.length > 0 ? trimmedNote : null,
      });
      if (!mountedRef.current || modalEpochRef.current !== epoch) {
        return;
      }
      onClose();
    } catch (error) {
      if (isApiError(error) && (error.status === 409 || error.status === 422)) {
        void queryClient.invalidateQueries({
          queryKey: queryKeys.consultationDetail(targetConsultationId),
        });
        void queryClient.invalidateQueries({
          queryKey: queryKeys.consultationsRoot,
        });
      }
      if (!mountedRef.current || modalEpochRef.current !== epoch) {
        return;
      }
      setSubmitError(mapDomainErrorMessage(error, RU.consultations.closeError));
    }
  };

  return (
    <Dialog
      open={open}
      onClose={handleSafeClose}
      title={RU.consultations.closeModalTitle}
      description={RU.consultations.closeModalDescription}
      maxWidth="sm"
    >
      <form
        onSubmit={(event) => void handleSubmit(event)}
        className="space-y-4"
        noValidate
      >
        <Select
          label={RU.consultations.outcomeLabel}
          options={OUTCOME_OPTIONS}
          value={outcome}
          disabled={closeMutation.isPending}
          onChange={(event) => {
            const next = event.target.value;
            if (isConsultationOutcome(next)) {
              setOutcome(next);
            }
          }}
        />

        <div>
          <label
            htmlFor={noteId}
            className="mb-1.5 block text-sm font-medium text-ink"
          >
            {RU.consultations.closingNoteLabel}
          </label>
          <textarea
            id={noteId}
            rows={4}
            maxLength={4000}
            disabled={closeMutation.isPending}
            placeholder={RU.consultations.closingNotePlaceholder}
            value={closingNote}
            onChange={(event) => setClosingNote(event.target.value)}
            className="block w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-ink-muted focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20 disabled:cursor-not-allowed disabled:bg-surface-subtle"
          />
          <p className="mt-1 text-right text-xs tabular-nums text-ink-muted">
            {closingNote.length} / 4000
          </p>
        </div>

        {submitError ? <Alert variant="error">{submitError}</Alert> : null}

        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
          <Button
            type="button"
            variant="secondary"
            disabled={closeMutation.isPending}
            onClick={handleSafeClose}
          >
            {RU.common.cancel}
          </Button>
          <Button
            type="submit"
            variant="primary"
            loading={closeMutation.isPending}
          >
            {closeMutation.isPending
              ? RU.consultations.closingButton
              : RU.consultations.confirmCloseButton}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
