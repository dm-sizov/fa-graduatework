import { useEffect, useRef, useState } from "react";
import { Check, Copy } from "lucide-react";

import { RU } from "../../i18n/ru";
import { copyToClipboard, formatDateTime } from "../../lib/clinical";
import { Alert, Button } from "../ui";

export interface InviteUrlBoxProps {
  inviteUrl: string;
  expiresAt?: string | null;
  label: string;
  hint?: string;
}

export function InviteUrlBox({
  inviteUrl,
  expiresAt,
  label,
  hint,
}: InviteUrlBoxProps) {
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState<string | null>(null);
  const timerRef = useRef<number | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    setCopied(false);
    setCopyError(null);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, [inviteUrl]);

  const handleCopy = async () => {
    setCopyError(null);
    const ok = await copyToClipboard(inviteUrl);
    if (!mountedRef.current) {
      return;
    }
    if (!ok) {
      setCopied(false);
      setCopyError(RU.common.copyError);
      return;
    }
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      if (mountedRef.current) {
        setCopied(false);
      }
      timerRef.current = null;
    }, 2500);
  };

  return (
    <div className="space-y-2.5 rounded-md border border-border bg-canvas p-3">
      <div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-center">
        <input
          type="text"
          readOnly
          value={inviteUrl}
          aria-label={label}
          onFocus={(event) => event.currentTarget.select()}
          className="h-9 min-w-0 flex-1 rounded-md border border-border-strong bg-surface px-2.5 font-mono text-xs text-ink focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20"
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
          <span>{copied ? RU.common.copied : RU.common.copy}</span>
        </Button>
      </div>

      {expiresAt || hint ? (
        <div className="space-y-0.5 text-xs text-ink-secondary">
          {expiresAt ? (
            <p className="tabular-nums">
              {RU.common.expiresAtPrefix} {formatDateTime(expiresAt)}
            </p>
          ) : null}
          {hint ? <p className="text-ink-muted">{hint}</p> : null}
        </div>
      ) : null}

      {copyError ? <Alert variant="warning">{copyError}</Alert> : null}
    </div>
  );
}
