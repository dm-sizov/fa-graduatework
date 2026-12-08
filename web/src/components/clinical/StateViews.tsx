import type { ReactNode } from "react";
import { Loader2, type LucideIcon } from "lucide-react";

import { RU } from "../../i18n/ru";
import { Alert, Button, Card, CardContent } from "../ui";

export interface LoadingStateProps {
  label?: string;
}

export function LoadingState({ label = RU.common.loading }: LoadingStateProps) {
  return (
    <Card>
      <CardContent className="flex items-center justify-center gap-2.5 py-10 text-sm text-ink-secondary">
        <Loader2
          className="h-4 w-4 animate-spin text-accent"
          aria-hidden="true"
        />
        <span>{label}</span>
      </CardContent>
    </Card>
  );
}

export interface EmptyStateProps {
  icon?: LucideIcon;
  title: string;
  description: string;
  action?: ReactNode;
}

export function EmptyState({
  icon: Icon,
  title,
  description,
  action,
}: EmptyStateProps) {
  return (
    <Card>
      <CardContent className="flex flex-col items-center justify-center py-10 text-center">
        {Icon ? (
          <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-md border border-border bg-surface-subtle text-ink-muted">
            <Icon className="h-5 w-5" aria-hidden="true" />
          </div>
        ) : null}
        <h2 className="text-sm font-semibold text-ink">{title}</h2>
        <p className="mt-1 max-w-md text-sm text-ink-secondary">
          {description}
        </p>
        {action ? <div className="mt-4">{action}</div> : null}
      </CardContent>
    </Card>
  );
}

export interface ErrorStateProps {
  message: string;
  onRetry?: () => void;
}

export function ErrorState({ message, onRetry }: ErrorStateProps) {
  return (
    <Card>
      <CardContent className="space-y-4">
        <Alert variant="error">{message}</Alert>
        {onRetry ? (
          <div>
            <Button variant="secondary" size="sm" onClick={onRetry}>
              {RU.common.retry}
            </Button>
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
