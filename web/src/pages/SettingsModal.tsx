import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";

import { useAuth } from "../api/auth";
import { apiClient, extractApiError } from "../api/client";
import { Alert, Badge, Button, Dialog } from "../components/ui";
import { RU } from "../i18n/ru";
import { mapDomainErrorMessage } from "../lib/clinical";

export interface SettingsModalProps {
  open: boolean;
  onClose: () => void;
}

interface BindLinkState {
  bindUrl: string;
  expiresAt: string;
}

function formatExpiry(isoString: string): string {
  const parsed = new Date(isoString);
  if (Number.isNaN(parsed.getTime())) {
    return isoString;
  }
  return new Intl.DateTimeFormat("ru-RU", {
    hour: "2-digit",
    minute: "2-digit",
    day: "2-digit",
    month: "2-digit",
  }).format(parsed);
}

export function SettingsModal({ open, onClose }: SettingsModalProps) {
  const { doctor, updateDoctor, refreshMe } = useAuth();
  const [savingLlm, setSavingLlm] = useState(false);
  const [llmMessage, setLlmMessage] = useState<string | null>(null);
  const [llmError, setLlmError] = useState<string | null>(null);

  const [generatingBind, setGeneratingBind] = useState(false);
  const [bindData, setBindData] = useState<BindLinkState | null>(null);
  const [bindError, setBindError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState<string | null>(null);

  const copyTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  // Эпоха открытия отсекает запоздалые ответы и таймеры после закрытия окна настроек или смены врача.
  const modalEpochRef = useRef(0);
  const llmAbortRef = useRef<AbortController | null>(null);
  const bindAbortRef = useRef<AbortController | null>(null);
  const doctorId = doctor?.id ?? null;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      modalEpochRef.current += 1;
      llmAbortRef.current?.abort();
      llmAbortRef.current = null;
      bindAbortRef.current?.abort();
      bindAbortRef.current = null;
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
        copyTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    modalEpochRef.current += 1;
    llmAbortRef.current?.abort();
    llmAbortRef.current = null;
    bindAbortRef.current?.abort();
    bindAbortRef.current = null;
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }

    setSavingLlm(false);
    setGeneratingBind(false);

    if (!open) {
      setLlmMessage(null);
      setLlmError(null);
      setBindData(null);
      setBindError(null);
      setCopied(false);
      setCopyError(null);
    } else if (doctorId) {
      void refreshMe();
    }
  }, [open, doctorId, refreshMe]);

  useEffect(() => {
    setBindData(null);
  }, [doctorId]);

  if (!doctor) {
    return null;
  }

  const isSessionActive = (epoch: number) =>
    mountedRef.current && open && modalEpochRef.current === epoch;

  const handleToggleLlm = async () => {
    if (savingLlm || !doctor.global_llm_enabled) {
      return;
    }

    const epoch = modalEpochRef.current;
    llmAbortRef.current?.abort();
    const controller = new AbortController();
    llmAbortRef.current = controller;
    setSavingLlm(true);
    setLlmMessage(null);
    setLlmError(null);

    try {
      const { data, error, response } = await apiClient.PATCH(
        "/api/v1/doctor/settings",
        {
          body: { llm_enabled: !doctor.llm_enabled },
          signal: controller.signal,
        },
      );

      if (!isSessionActive(epoch)) {
        return;
      }

      if (!data) {
        const apiError = extractApiError(error, response);
        setLlmError(mapDomainErrorMessage(apiError, RU.common.saveError));
        return;
      }

      updateDoctor(data.doctor);
      setLlmMessage(
        data.doctor.llm_enabled
          ? RU.settings.llmSavedEnabled
          : RU.settings.llmSavedDisabled,
      );
    } catch {
      if (isSessionActive(epoch)) {
        setLlmError(RU.common.saveError);
      }
    } finally {
      if (isSessionActive(epoch)) {
        setSavingLlm(false);
      }
    }
  };

  const handleGenerateBindLink = async () => {
    if (generatingBind) {
      return;
    }

    const epoch = modalEpochRef.current;
    bindAbortRef.current?.abort();
    const controller = new AbortController();
    bindAbortRef.current = controller;
    setGeneratingBind(true);
    setBindError(null);
    setCopied(false);
    setCopyError(null);

    try {
      const { data, error, response } = await apiClient.POST(
        "/api/v1/doctor/telegram-bind-token",
        { signal: controller.signal },
      );

      if (!isSessionActive(epoch)) {
        return;
      }

      if (!data) {
        const apiError = extractApiError(error, response);
        setBindError(mapDomainErrorMessage(apiError, RU.common.requestError));
        return;
      }

      setBindData({
        bindUrl: data.bind_url,
        expiresAt: data.expires_at,
      });
    } catch {
      if (isSessionActive(epoch)) {
        setBindError(RU.common.requestError);
      }
    } finally {
      if (isSessionActive(epoch)) {
        setGeneratingBind(false);
      }
    }
  };

  const handleCopy = async () => {
    if (!bindData) {
      return;
    }

    const epoch = modalEpochRef.current;
    setCopyError(null);

    try {
      if (!navigator.clipboard || !navigator.clipboard.writeText) {
        throw new Error("Clipboard API unavailable");
      }
      await navigator.clipboard.writeText(bindData.bindUrl);
      if (!isSessionActive(epoch)) {
        return;
      }
      setCopied(true);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        if (isSessionActive(epoch)) {
          setCopied(false);
        }
        copyTimerRef.current = null;
      }, 2500);
    } catch {
      if (isSessionActive(epoch)) {
        setCopied(false);
        setCopyError(RU.settings.copyError);
      }
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={RU.settings.title}
      description={RU.settings.description}
      maxWidth="lg"
    >
      <div className="space-y-6">
        <section className="space-y-3">
          <div className="flex items-start justify-between gap-4">
            <div className="min-w-0">
              <h3 className="text-sm font-semibold text-ink">
                {RU.settings.llmHeading}
              </h3>
              <p className="mt-1 text-xs leading-relaxed text-ink-secondary">
                {RU.settings.llmDescription}
              </p>
            </div>

            <button
              type="button"
              role="switch"
              aria-checked={doctor.global_llm_enabled && doctor.llm_enabled}
              aria-label={RU.settings.llmToggleLabel}
              disabled={savingLlm || !doctor.global_llm_enabled}
              onClick={() => void handleToggleLlm()}
              className={`relative mt-0.5 inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-50 ${
                doctor.global_llm_enabled && doctor.llm_enabled
                  ? "border-accent bg-accent"
                  : "border-border-strong bg-surface-subtle"
              }`}
            >
              <span
                aria-hidden="true"
                className={`inline-block h-4 w-4 rounded-full bg-surface shadow-xs transition-transform ${
                  doctor.global_llm_enabled && doctor.llm_enabled
                    ? "translate-x-5"
                    : "translate-x-1"
                }`}
              />
            </button>
          </div>

          {!doctor.global_llm_enabled ? (
            <Alert variant="info">{RU.settings.llmGloballyDisabled}</Alert>
          ) : null}

          {llmMessage ? <Alert variant="success">{llmMessage}</Alert> : null}

          {llmError ? <Alert variant="error">{llmError}</Alert> : null}
        </section>

        <section className="space-y-3 border-t border-border pt-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-ink">
              {RU.settings.telegramHeading}
            </h3>
            <Badge variant={doctor.telegram_bound ? "ok" : "neutral"}>
              {doctor.telegram_bound
                ? RU.settings.telegramBound
                : RU.settings.telegramUnbound}
            </Badge>
          </div>

          <p className="text-xs leading-relaxed text-ink-secondary">
            {RU.settings.telegramDescription}
          </p>

          <div>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              loading={generatingBind}
              onClick={() => void handleGenerateBindLink()}
            >
              {generatingBind
                ? RU.settings.generatingLink
                : bindData !== null
                  ? RU.settings.regenerateBindLink
                  : RU.settings.generateLink}
            </Button>
          </div>

          {bindError ? <Alert variant="error">{bindError}</Alert> : null}

          {bindData ? (
            <div className="space-y-2.5 rounded-md border border-border bg-canvas p-3">
              <div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-center">
                <input
                  type="text"
                  readOnly
                  value={bindData.bindUrl}
                  aria-label={RU.settings.bindUrlLabel}
                  onFocus={(event) => event.currentTarget.select()}
                  className="h-8 min-w-0 flex-1 rounded-md border border-border-strong bg-surface px-2.5 font-mono text-xs text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20"
                />
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => void handleCopy()}
                  className="shrink-0"
                >
                  {copied ? (
                    <Check
                      className="h-3.5 w-3.5 text-clinical-ok-text"
                      aria-hidden="true"
                    />
                  ) : (
                    <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                  )}
                  <span>{copied ? RU.settings.copied : RU.settings.copy}</span>
                </Button>
              </div>

              <div className="space-y-0.5 text-xs text-ink-secondary">
                <p className="tabular-nums">
                  {RU.settings.expiresPrefix}{" "}
                  {formatExpiry(bindData.expiresAt)}
                </p>
                <p className="text-ink-muted">{RU.settings.openHint}</p>
              </div>

              {copyError ? <Alert variant="warning">{copyError}</Alert> : null}
            </div>
          ) : null}
        </section>
      </div>
    </Dialog>
  );
}
