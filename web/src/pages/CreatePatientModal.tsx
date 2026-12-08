import { useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import { InviteUrlBox } from "../components/clinical/InviteUrlBox";
import {
  Alert,
  Badge,
  Button,
  Dialog,
  Input,
  Select,
  type SelectOption,
} from "../components/ui";
import {
  useCreatePatient,
  useProtocols,
  type CreatePatientResponse,
} from "../hooks/usePatients";
import { RU } from "../i18n/ru";
import { COMMON_TIMEZONES, mapDomainErrorMessage } from "../lib/clinical";

export interface CreatePatientModalProps {
  open: boolean;
  onClose: () => void;
}

const TIME_HHMM_RE = /^(?:[01]\d|2[0-3]):[0-5]\d$/;

export function CreatePatientModal({ open, onClose }: CreatePatientModalProps) {
  const navigate = useNavigate();
  const protocolsQuery = useProtocols(open);
  const createPatient = useCreatePatient();

  const [displayName, setDisplayName] = useState("");
  const [templateId, setTemplateId] = useState("");
  const [timezone, setTimezone] = useState("Europe/Moscow");
  const [useQuietHours, setUseQuietHours] = useState(false);
  const [quietStart, setQuietStart] = useState("22:00");
  const [quietEnd, setQuietEnd] = useState("08:00");

  const [nameError, setNameError] = useState<string | null>(null);
  const [quietError, setQuietError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [created, setCreated] = useState<CreatePatientResponse | null>(null);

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
    setDisplayName("");
    setTemplateId("");
    setTimezone("Europe/Moscow");
    setUseQuietHours(false);
    setQuietStart("22:00");
    setQuietEnd("08:00");
    setNameError(null);
    setQuietError(null);
    setSubmitError(null);
    setCreated(null);
  }, [open]);

  const handleSafeClose = () => {
    if (!createPatient.isPending) {
      onClose();
    }
  };

  const protocols = protocolsQuery.data?.items ?? [];
  const selectedProtocol = protocols.find((p) => p.id === templateId) ?? null;

  const protocolOptions: SelectOption[] = [
    { value: "", label: RU.patients.protocolNoneOption },
    ...protocols.map((protocol) => ({
      value: protocol.id,
      label: `${protocol.title} (v${protocol.version})`,
    })),
  ];

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (createPatient.isPending) {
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
      const result = await createPatient.mutateAsync({
        display_name: trimmedName,
        timezone,
        template_id: templateId.length > 0 ? templateId : null,
        quiet_hours: useQuietHours
          ? { start: trimmedStart, end: trimmedEnd }
          : null,
      });
      if (!mountedRef.current || modalEpochRef.current !== epoch) {
        return;
      }
      setCreated(result);
    } catch (error) {
      if (!mountedRef.current || modalEpochRef.current !== epoch) {
        return;
      }
      setSubmitError(mapDomainErrorMessage(error, RU.patients.createError));
    }
  };

  const handleOpenCard = () => {
    if (!created) {
      return;
    }
    const targetId = created.patient.id;
    onClose();
    navigate(`/patients/${targetId}`);
  };

  return (
    <Dialog
      open={open}
      onClose={handleSafeClose}
      title={RU.patients.createModalTitle}
      description={
        created ? undefined : RU.patients.createModalDescription
      }
      maxWidth="md"
    >
      {created ? (
        <div className="space-y-4">
          <Alert variant="success" title={RU.patients.createdSuccessTitle}>
            <div className="mt-1 flex flex-wrap items-center gap-2">
              <span className="font-medium text-ink">
                {created.patient.display_name}
              </span>
              {created.plan ? (
                <Badge variant="accent">{RU.patients.createdPlanBadge}</Badge>
              ) : null}
            </div>
          </Alert>

          {created.invite_url ? (
            <InviteUrlBox
              inviteUrl={created.invite_url}
              label={RU.patients.inviteUrlLabel}
              hint={RU.patients.inviteOneTimeHint}
            />
          ) : null}

          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
            <Button type="button" variant="secondary" onClick={onClose}>
              {RU.common.done}
            </Button>
            <Button type="button" variant="primary" onClick={handleOpenCard}>
              {RU.patients.openCard}
            </Button>
          </div>
        </div>
      ) : (
        <form onSubmit={(event) => void handleSubmit(event)} className="space-y-4" noValidate>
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

          <div className="space-y-2">
            <Select
              label={RU.patients.protocolLabel}
              options={protocolOptions}
              value={templateId}
              disabled={protocolsQuery.isLoading}
              onChange={(event) => setTemplateId(event.target.value)}
            />

            {protocolsQuery.isError ? (
              <Alert variant="warning">{RU.patients.protocolsLoadError}</Alert>
            ) : null}

            {selectedProtocol?.is_illustrative ? (
              <Alert variant="info">
                {RU.patients.protocolIllustrativeNote}
              </Alert>
            ) : null}
          </div>

          <Select
            label={RU.patients.timezoneLabel}
            options={COMMON_TIMEZONES}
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
              disabled={createPatient.isPending}
              onClick={handleSafeClose}
            >
              {RU.common.cancel}
            </Button>
            <Button
              type="submit"
              variant="primary"
              loading={createPatient.isPending}
            >
              {createPatient.isPending
                ? RU.patients.creating
                : RU.patients.createSubmit}
            </Button>
          </div>
        </form>
      )}
    </Dialog>
  );
}
