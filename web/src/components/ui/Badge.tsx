import type { HTMLAttributes } from "react";

export type BadgeVariant =
  | "ok"
  | "watch"
  | "contact_doctor"
  | "urgent"
  | "neutral"
  | "accent";

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: BadgeVariant;
}

const VARIANT_CLASSES: Record<BadgeVariant, string> = {
  ok: "bg-clinical-ok-bg text-clinical-ok-text border-clinical-ok-border",
  watch:
    "bg-clinical-watch-bg text-clinical-watch-text border-clinical-watch-border",
  contact_doctor:
    "bg-clinical-contact-bg text-clinical-contact-text border-clinical-contact-border",
  urgent:
    "bg-clinical-urgent-bg text-clinical-urgent-text border-clinical-urgent-border",
  neutral:
    "bg-clinical-neutral-bg text-clinical-neutral-text border-clinical-neutral-border",
  accent: "bg-accent-soft text-accent border-accent-border",
};

export function Badge({
  variant = "neutral",
  className = "",
  ...rest
}: BadgeProps) {
  return (
    <span
      className={`inline-flex items-center whitespace-nowrap rounded-md border px-2 py-0.5 text-xs font-medium leading-4 tabular-nums ${VARIANT_CLASSES[variant]} ${className}`.trim()}
      {...rest}
    />
  );
}
