import { Download, ImageOff } from "lucide-react";

import type { ConsultationMessageResponse } from "../hooks/useClinicalWork";
import { RU } from "../i18n/ru";
import {
  buildAttachmentUrl,
  formatBytes,
  formatDateTime,
} from "../lib/clinical";

export interface ConsultationMessageBubbleProps {
  consultationId: string;
  message: ConsultationMessageResponse;
  failedAttachmentIds: ReadonlySet<string>;
  onAttachmentError: (attachmentId: string) => void;
  onOpenLightbox: (src: string, alt: string) => void;
}

export function ConsultationMessageBubble({
  consultationId,
  message,
  failedAttachmentIds,
  onAttachmentError,
  onOpenLightbox,
}: ConsultationMessageBubbleProps) {
  const isDoctor = message.author === "doctor";
  const isSystem = message.author === "system";

  const wrapperAlign = isSystem
    ? "justify-center"
    : isDoctor
      ? "justify-end"
      : "justify-start";

  const bubbleClasses = isSystem
    ? "max-w-xl border-border bg-canvas text-ink-secondary"
    : isDoctor
      ? "max-w-xl border-accent-border bg-accent-soft/50 text-ink"
      : "max-w-xl border-border bg-surface text-ink";

  const attachments = message.attachments ?? [];

  return (
    <div className={`flex ${wrapperAlign}`}>
      <article
        className={`w-full rounded-lg border px-4 py-3 shadow-xs ${bubbleClasses}`}
      >
        <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs">
          <span className="font-medium text-ink">
            {RU.consultationAuthor[message.author]}
          </span>
          <span className="tabular-nums text-ink-muted">
            {formatDateTime(message.created_at)}
          </span>
        </div>

        <p className="whitespace-pre-wrap break-words text-sm leading-relaxed text-ink">
          {message.body}
        </p>

        {attachments.length > 0 ? (
          <div className="mt-3 flex flex-wrap gap-3">
            {attachments.map((att, index) => {
              const src = buildAttachmentUrl(consultationId, att.id);
              const alt = `${RU.consultations.attachmentAltPrefix} ${index + 1}`;
              const isFailed = failedAttachmentIds.has(att.id);

              if (isFailed) {
                return (
                  <div
                    key={att.id}
                    className="flex items-center gap-2 rounded-md border border-border bg-canvas px-3 py-2 text-xs text-ink-secondary"
                  >
                    <ImageOff
                      className="h-4 w-4 shrink-0 text-ink-muted"
                      aria-hidden="true"
                    />
                    <div>
                      <p className="font-medium text-ink">
                        {RU.consultations.attachmentError}
                      </p>
                      <p className="tabular-nums text-ink-muted">
                        {formatBytes(att.size_bytes)}
                      </p>
                    </div>
                  </div>
                );
              }

              return (
                <div
                  key={att.id}
                  className="overflow-hidden rounded-md border border-border bg-canvas"
                >
                  <button
                    type="button"
                    onClick={() => onOpenLightbox(src, alt)}
                    className="group block text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
                  >
                    <img
                      src={src}
                      alt={alt}
                      loading="lazy"
                      onError={() => onAttachmentError(att.id)}
                      className="h-32 w-40 object-cover transition-opacity group-hover:opacity-90"
                    />
                  </button>
                  <div className="flex items-center justify-between gap-2 px-2 py-1 text-xs tabular-nums text-ink-secondary">
                    <span>{formatBytes(att.size_bytes)}</span>
                    <a
                      href={src}
                      download
                      className="inline-flex items-center gap-1 text-accent transition-colors hover:text-accent-hover"
                      aria-label={RU.consultations.downloadAttachment}
                    >
                      <Download className="h-3 w-3" aria-hidden="true" />
                    </a>
                  </div>
                </div>
              );
            })}
          </div>
        ) : null}
      </article>
    </div>
  );
}
