import { useEffect, useRef, useState, type FormEvent } from "react";

import {
  Alert,
  Button,
  Dialog,
  Input,
  Select,
  type SelectOption,
} from "../components/ui";
import { useUpdatePatient, type PatientSummary } from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import { COMMON_TIMEZONES, mapDomainErrorMessage } from "../lib/clinical";

export interface EditPatientModalProps {
  open: boolean;
  patient: PatientSummary;
  onClose: () => void;
}

const TIME_HHMM_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

export function EditPatientModal({
  open,
  patient,
  onClose,
}: EditPatientModalProps) {
  const updatePatient = useUpdatePatient(patient.id);

  const [displayName, setDisplayName] = useState(patient.display_name);
  const [timezone, setTimezone] = useState(patient.timezone);
  const [useQuietHours, setUseQuietHours] = useState(
    Boolean(patient.quiet_hours),
  );
  const [quietStart, setQuietStart] = useState(
    patient.quiet_hours?.start ?? "22:00",
  );
  const [quietEnd, setQuietEnd] = useState(
    patient.quiet_hours?.end ?? "08:00",
  );

  const [nameError, setNameError] = useState<string | null>(null);
  const [quietError, setQuietError] = useState<string | null>(null);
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

  const patientRef = useRef(patient);
  patientRef.current = patient;

  useEffect(() => {
    modalEpochRef.current += 1;
    if (!open) {
      return;
    }
    const current = patientRef.current;
    setDisplayName(current.display_name);
    setTimezone(current.timezone);
    setUseQuietHours(Boolean(current.quiet_hours));
    setQuietStart(current.quiet_hours?.start ?? "22:00");
    setQuietEnd(current.quiet_hours?.end ?? "08:00");
    setNameError(null);
    setQuietError(null);
    setSubmitError(null);
  }, [open, patient.id]);

  const timezoneOptions: SelectOption[] = COMMON_TIMEZONES.some(
    (option) => option.value === timezone,
  )
    ? [...COMMON_TIMEZONES]
    : [{ value: timezone, label: timezone }, ...COMMON_TIMEZONES];

  const handleSafeClose = () => {
    if (!updatePatient.isPending) {
      onClose();
    }
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (updatePatient.isPending) {
      return;
    }

    const trimmedName = displayName.trim();
    const trimmedStart = quietStart.trim();
    const trimmedEnd = quietEnd.trim();
    let hasError = false;

    if (trimmedName.length === 0 || trimmedName.length > 120) {
      setNameError(RU.patients.displayNameRequired);
      hasError = true;
    } else {
      setNameError(null);
    }

    if (useQuietHours) {
      if (!TIME_HHMM_RE.test(trimmedStart) || !TIME_HHMM_RE.test(trimmedEnd)) {
        setQuietError(RU.patients.quietHoursInvalid);
        hasError = true;
      } else if (trimmedStart === trimmedEnd) {
        setQuietError(RU.editPatient.quietHoursSameError);
        hasError = true;
      } else {
        setQuietError(null);
      }
    } else {
      setQuietError(null);
    }

    if (hasError) {
      return;
    }

    const epoch = modalEpochRef.current;
    setSubmitError(null);

    try {
      await updatePatient.mutateAsync({
        display_name: trimmedName,
        timezone,
        quiet_hours: useQuietHours
          ? { start: trimmedStart, end: trimmedEnd }
          : null,
      });
      if (!mountedRef.current || modalEpochRef.current !== epoch) {
        return;
      }
      onClose();
    } catch (error) {
      if (!mountedRef.current || modalEpochRef.current !== epoch) {
        return;
      }
      setSubmitError(mapDomainErrorMessage(error, RU.editPatient.saveError));
    }
  };

  return (
    <Dialog
      open={open}
      onClose={handleSafeClose}
      title={RU.editPatient.title}
      description={RU.editPatient.description}
      maxWidth="md"
    >
      <form
        onSubmit={(event) => void handleSubmit(event)}
        className="space-y-4"
        noValidate
      >
        <Input
          label={RU.patients.displayNameLabel}
          placeholder={RU.patients.displayNamePlaceholder}
          value={displayName}
          maxLength={120}
          required
          error={nameError ?? undefined}
          onChange={(event) => {
            setDisplayName(event.target.value);
            if (nameError) {
              setNameError(null);
            }
          }}
        />

        <Select
          label={RU.patients.timezoneLabel}
          options={timezoneOptions}
          value={timezone}
          onChange={(event) => setTimezone(event.target.value)}
        />

        <div className="space-y-3 rounded-md border border-border bg-canvas p-3.5">
          <label className="flex cursor-pointer items-center gap-2 text-sm font-medium text-ink">
            <input
              type="checkbox"
              checked={useQuietHours}
              onChange={(event) => {
                setUseQuietHours(event.target.checked);
                setQuietError(null);
              }}
              className="h-4 w-4 rounded border-border-strong text-accent focus:ring-accent"
            />
            <span>{RU.patients.quietHoursToggle}</span>
          </label>

          {useQuietHours ? (
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Input
                label={RU.patients.quietHoursStartLabel}
                value={quietStart}
                placeholder="22:00"
                maxLength={5}
                onChange={(event) => {
                  setQuietStart(event.target.value);
                  if (quietError) {
                    setQuietError(null);
                  }
                }}
              />
              <Input
                label={RU.patients.quietHoursEndLabel}
                value={quietEnd}
                placeholder="08:00"
                maxLength={5}
                onChange={(event) => {
                  setQuietEnd(event.target.value);
                  if (quietError) {
                    setQuietError(null);
                  }
                }}
              />
            </div>
          ) : null}

          {quietError ? (
            <p role="alert" className="text-xs text-clinical-urgent-text">
              {quietError}
            </p>
          ) : null}
        </div>

        {submitError ? <Alert variant="error">{submitError}</Alert> : null}

        <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
          <Button
            type="button"
            variant="secondary"
            disabled={updatePatient.isPending}
            onClick={handleSafeClose}
          >
            {RU.common.cancel}
          </Button>
          <Button
            type="submit"
            variant="primary"
            loading={updatePatient.isPending}
          >
            {updatePatient.isPending
              ? RU.editPatient.saving
              : RU.editPatient.saveSubmit}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}
