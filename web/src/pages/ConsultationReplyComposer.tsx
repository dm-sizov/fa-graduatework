import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Loader2, PenLine, Send } from "lucide-react";

import { useAuth } from "../api/auth";
import { Alert, Button } from "../components/ui";
import {
  useLlmArtifactPolling,
  useRequestLlmDraft,
  useSendConsultationMessage,
  type LlmArtifactResponse,
} from "../hooks/useClinicalWork";
import { RU } from "../i18n/ru";
import {
  mapDomainErrorMessage,
  stripLlmDisclaimerPrefix,
} from "../lib/clinical";

export interface ConsultationReplyComposerProps {
  consultationId: string;
  latestDraft?: LlmArtifactResponse | null;
}

export function ConsultationReplyComposer({
  consultationId,
  latestDraft,
}: ConsultationReplyComposerProps) {
  const { doctor } = useAuth();
  const replyTextareaId = useId();

  const [replyBody, setReplyBody] = useState("");
  const [replyError, setReplyError] = useState<string | null>(null);
  const [isAiDraftBannerVisible, setIsAiDraftBannerVisible] = useState(false);
  const [pendingDraftText, setPendingDraftText] = useState<string | null>(null);
  const [draftArtifactId, setDraftArtifactId] = useState<string | null>(null);
  const [draftRequestError, setDraftRequestError] = useState<string | null>(
    null,
  );

  const mountedRef = useRef(true);
  const activeConsultationIdRef = useRef(consultationId);
  activeConsultationIdRef.current = consultationId;
  const replyBodyRef = useRef(replyBody);
  replyBodyRef.current = replyBody;
  const draftRequestEpochRef = useRef(0);
  const replyRequestEpochRef = useRef(0);
  const appliedArtifactIdRef = useRef<string | null>(null);
  const resumedDraftIdRef = useRef<string | null>(null);

  const sendMessage = useSendConsultationMessage(consultationId);
  const requestDraft = useRequestLlmDraft();

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    draftRequestEpochRef.current += 1;
    replyRequestEpochRef.current += 1;
    setReplyBody("");
    setReplyError(null);
    setIsAiDraftBannerVisible(false);
    setPendingDraftText(null);
    setDraftArtifactId(null);
    setDraftRequestError(null);
    appliedArtifactIdRef.current = null;
    resumedDraftIdRef.current = null;
  }, [consultationId]);

  useEffect(() => {
    if (!latestDraft || draftArtifactId !== null) {
      return;
    }
    if (
      latestDraft.status === "pending" &&
      resumedDraftIdRef.current !== latestDraft.id
    ) {
      resumedDraftIdRef.current = latestDraft.id;
      setDraftArtifactId(latestDraft.id);
      return;
    }
    if (
      latestDraft.status === "ready" &&
      latestDraft.content &&
      appliedArtifactIdRef.current !== latestDraft.id
    ) {
      appliedArtifactIdRef.current = latestDraft.id;
      const cleanDraft = stripLlmDisclaimerPrefix(latestDraft.content);
      if (cleanDraft.trim().length > 0) {
        if (replyBodyRef.current.trim().length === 0) {
          setReplyBody(cleanDraft);
          setIsAiDraftBannerVisible(true);
        } else {
          setPendingDraftText(cleanDraft);
        }
      }
    }
  }, [latestDraft, draftArtifactId]);

  const {
    artifact: polledDraft,
    isPolling: isDraftPolling,
    isTimeout: isDraftTimeout,
    error: draftPollError,
  } = useLlmArtifactPolling({
    artifactId: draftArtifactId,
  });

  useEffect(() => {
    if (
      !polledDraft ||
      polledDraft.status !== "ready" ||
      polledDraft.id !== draftArtifactId ||
      !polledDraft.content ||
      appliedArtifactIdRef.current === polledDraft.id
    ) {
      return;
    }
    appliedArtifactIdRef.current = polledDraft.id;
    const cleanDraft = stripLlmDisclaimerPrefix(polledDraft.content);
    if (cleanDraft.trim().length === 0) {
      return;
    }
    // Не перезаписываем набранный врачом текст без явного подтверждения.
    if (replyBodyRef.current.trim().length === 0) {
      setReplyBody(cleanDraft);
      setIsAiDraftBannerVisible(true);
      setPendingDraftText(null);
      setReplyError(null);
    } else {
      setPendingDraftText(cleanDraft);
    }
  }, [polledDraft, draftArtifactId]);

  const isGlobalLlmEnabled = Boolean(doctor?.global_llm_enabled);
  const isDoctorLlmEnabled = Boolean(doctor?.llm_enabled);
  const canUseLlm = isGlobalLlmEnabled && isDoctorLlmEnabled;

  let llmDisabledReason: string | null = null;
  if (!isGlobalLlmEnabled) {
    llmDisabledReason = RU.llm.disabledGlobal;
  } else if (!isDoctorLlmEnabled) {
    llmDisabledReason = RU.llm.disabledDoctor;
  }

  const isDraftBusy = requestDraft.isPending || isDraftPolling;

  const draftFailureMessage = draftRequestError
    ? draftRequestError
    : isDraftTimeout
      ? RU.llm.timeout
      : draftPollError
        ? mapDomainErrorMessage(draftPollError, RU.llm.failed)
        : polledDraft?.status === "failed"
          ? RU.llm.failed
          : null;

  const handleRequestDraft = async () => {
    if (!canUseLlm || isDraftBusy) {
      return;
    }
    const targetConsultationId = consultationId;
    const epoch = ++draftRequestEpochRef.current;

    setDraftRequestError(null);
    setPendingDraftText(null);
    setDraftArtifactId(null);
    appliedArtifactIdRef.current = null;

    try {
      const queued = await requestDraft.mutateAsync(targetConsultationId);
      if (
        !mountedRef.current ||
        activeConsultationIdRef.current !== targetConsultationId ||
        draftRequestEpochRef.current !== epoch
      ) {
        return;
      }
      setDraftArtifactId(queued.artifact_id);
    } catch (error) {
      if (
        !mountedRef.current ||
        activeConsultationIdRef.current !== targetConsultationId ||
        draftRequestEpochRef.current !== epoch
      ) {
        return;
      }
      setDraftRequestError(
        mapDomainErrorMessage(error, RU.consultations.draftRequestError),
      );
    }
  };

  const handleInsertPendingDraft = () => {
    if (!pendingDraftText) {
      return;
    }
    setReplyBody(pendingDraftText);
    setIsAiDraftBannerVisible(true);
    setPendingDraftText(null);
    setReplyError(null);
  };

  const handleSendReply = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (sendMessage.isPending) {
      return;
    }

    const trimmed = replyBody.trim();
    if (trimmed.length === 0) {
      setReplyError(RU.consultations.replyRequired);
      return;
    }
    if (trimmed.length > 4000) {
      setReplyError(RU.consultations.replyTooLong);
      return;
    }

    const targetConsultationId = consultationId;
    const epoch = ++replyRequestEpochRef.current;

    setReplyError(null);
    try {
      await sendMessage.mutateAsync(trimmed);
      if (
        !mountedRef.current ||
        activeConsultationIdRef.current !== targetConsultationId ||
        replyRequestEpochRef.current !== epoch
      ) {
        return;
      }
      setReplyBody("");
      setIsAiDraftBannerVisible(false);
      setPendingDraftText(null);
    } catch (error) {
      if (
        !mountedRef.current ||
        activeConsultationIdRef.current !== targetConsultationId ||
        replyRequestEpochRef.current !== epoch
      ) {
        return;
      }
      setReplyError(mapDomainErrorMessage(error, RU.consultations.sendError));
    }
  };

  return (
    <div className="space-y-2.5 border-t border-border pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          disabled={!canUseLlm || isDraftBusy}
          loading={isDraftBusy}
          onClick={() => void handleRequestDraft()}
        >
          {!isDraftBusy ? (
            <PenLine className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
          ) : null}
          <span>{RU.consultations.draftButton}</span>
        </Button>

        {llmDisabledReason ? (
          <span className="text-xs text-ink-muted">{llmDisabledReason}</span>
        ) : null}
      </div>

      {isDraftBusy ? (
        <div className="flex items-center gap-2 rounded-md border border-border bg-canvas px-3 py-2 text-xs text-ink-secondary">
          <Loader2
            className="h-3.5 w-3.5 animate-spin text-accent"
            aria-hidden="true"
          />
          <span>{RU.llm.generating}</span>
        </div>
      ) : null}

      {!isDraftBusy && polledDraft?.status === "blocked_by_gate" ? (
        <Alert variant="warning">{RU.llm.blockedByGate}</Alert>
      ) : null}

      {!isDraftBusy && polledDraft?.status === "validator_fallback" ? (
        <div className="space-y-2">
          <Alert variant="warning">{RU.llm.validatorFallback}</Alert>
          {polledDraft.content ? (
            <div className="rounded-md border border-border bg-canvas p-3">
              <p className="whitespace-pre-wrap break-words text-sm text-ink">
                {stripLlmDisclaimerPrefix(polledDraft.content) ||
                  polledDraft.content}
              </p>
            </div>
          ) : null}
        </div>
      ) : null}

      {!isDraftBusy && draftFailureMessage ? (
        <Alert variant="error">{draftFailureMessage}</Alert>
      ) : null}

      {pendingDraftText ? (
        <div className="space-y-2.5 rounded-md border border-clinical-watch-border bg-clinical-watch-bg/50 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-medium text-clinical-watch-text">
              {RU.llm.draftReviewBanner}
            </span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={handleInsertPendingDraft}
              >
                {RU.consultations.insertDraftButton}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setPendingDraftText(null)}
              >
                {RU.consultations.dismissDraftButton}
              </Button>
            </div>
          </div>
          <p className="whitespace-pre-wrap break-words rounded border border-border bg-surface p-2.5 text-sm text-ink">
            {pendingDraftText}
          </p>
        </div>
      ) : null}

      {isAiDraftBannerVisible ? (
        <Alert variant="warning">{RU.llm.draftReviewBanner}</Alert>
      ) : null}

      <form
        onSubmit={(event) => void handleSendReply(event)}
        className="space-y-2.5"
        noValidate
      >
        <div className="space-y-1.5">
          <span className="block text-xs font-medium text-ink-secondary">
            {RU.consultations.quickRepliesLabel}
          </span>
          <div className="flex flex-wrap gap-1.5">
            {RU.consultations.quickReplies.map((template) => (
              <button
                key={template.label}
                type="button"
                disabled={sendMessage.isPending}
                onClick={() => {
                  setReplyBody(template.text);
                  setIsAiDraftBannerVisible(false);
                  if (replyError) {
                    setReplyError(null);
                  }
                }}
                className="inline-flex items-center rounded-full border border-border-strong bg-canvas px-2.5 py-1 text-xs font-medium text-ink-secondary transition-colors hover:border-accent hover:bg-accent-soft/40 hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {template.label}
              </button>
            ))}
          </div>
        </div>

        <div>
          <label
            htmlFor={replyTextareaId}
            className="mb-1 block text-sm font-medium text-ink"
          >
            {RU.consultations.replyLabel}
          </label>
          <textarea
            id={replyTextareaId}
            rows={3}
            maxLength={4000}
            disabled={sendMessage.isPending}
            placeholder={RU.consultations.replyPlaceholder}
            value={replyBody}
            onChange={(event) => {
              setReplyBody(event.target.value);
              if (replyError) {
                setReplyError(null);
              }
            }}
            className="block w-full rounded-md border border-border-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-ink-muted focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20 disabled:cursor-not-allowed disabled:bg-surface-subtle"
          />
          <p className="mt-1 text-right text-xs tabular-nums text-ink-muted">
            {replyBody.length} / 4000
          </p>
        </div>

        {replyError ? <Alert variant="error">{replyError}</Alert> : null}

        <div className="flex justify-end">
          <Button
            type="submit"
            variant="primary"
            loading={sendMessage.isPending}
          >
            {!sendMessage.isPending ? (
              <Send className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            ) : null}
            <span>
              {sendMessage.isPending
                ? RU.consultations.sendingButton
                : RU.consultations.sendButton}
            </span>
          </Button>
        </div>
      </form>
    </div>
  );
}
