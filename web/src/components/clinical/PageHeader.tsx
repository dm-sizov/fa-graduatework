import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft } from "lucide-react";

export interface PageHeaderProps {
  title: string;
  subtitle?: string;
  backTo?: string;
  backLabel?: string;
  badges?: ReactNode;
  actions?: ReactNode;
  actionsLayout?: "inline" | "below";
}

export function PageHeader({
  title,
  subtitle,
  backTo,
  backLabel,
  badges,
  actions,
  actionsLayout = "inline",
}: PageHeaderProps) {
  return (
    <header className="space-y-3">
      {backTo && backLabel ? (
        <div>
          <Link
            to={backTo}
            className="inline-flex items-center gap-1.5 text-xs font-medium text-ink-secondary transition-colors hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1"
          >
            <ArrowLeft className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
            <span>{backLabel}</span>
          </Link>
        </div>
      ) : null}

      <div
        className={
          actionsLayout === "below"
            ? "flex flex-col gap-3"
            : "flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between"
        }
      >
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="break-words text-xl font-semibold leading-tight tracking-tight text-ink">
              {title}
            </h1>
            {badges ? (
              <div className="flex flex-wrap items-center gap-1.5">
                {badges}
              </div>
            ) : null}
          </div>
          {subtitle ? (
            <p className="text-sm text-ink-secondary">{subtitle}</p>
          ) : null}
        </div>

        {actions ? (
          <div
            className={
              actionsLayout === "below"
                ? "flex min-w-0 flex-wrap items-center gap-2"
                : "flex min-w-0 shrink-0 flex-wrap items-center gap-2 sm:justify-end"
            }
          >
            {actions}
          </div>
        ) : null}
      </div>
    </header>
  );
}
