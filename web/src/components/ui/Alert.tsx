import type { ReactNode } from "react";
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Info,
  type LucideIcon,
} from "lucide-react";

export type AlertVariant = "info" | "success" | "warning" | "error";

export interface AlertProps {
  variant?: AlertVariant;
  title?: string;
  children: ReactNode;
  className?: string;
}

const VARIANT_STYLES: Record<
  AlertVariant,
  { container: string; Icon: LucideIcon }
> = {
  info: {
    container:
      "bg-clinical-neutral-bg border-clinical-neutral-border text-clinical-neutral-text",
    Icon: Info,
  },
  success: {
    container:
      "bg-clinical-ok-bg border-clinical-ok-border text-clinical-ok-text",
    Icon: CheckCircle2,
  },
  warning: {
    container:
      "bg-clinical-watch-bg border-clinical-watch-border text-clinical-watch-text",
    Icon: AlertTriangle,
  },
  error: {
    container:
      "bg-clinical-urgent-bg border-clinical-urgent-border text-clinical-urgent-text",
    Icon: AlertCircle,
  },
};

export function Alert({
  variant = "info",
  title,
  children,
  className = "",
}: AlertProps) {
  const { container, Icon } = VARIANT_STYLES[variant];

  return (
    <div
      role={variant === "error" ? "alert" : "status"}
      className={`flex items-start gap-2.5 rounded-md border px-3.5 py-2.5 text-sm leading-relaxed ${container} ${className}`.trim()}
    >
      <Icon className="mt-0.5 h-4 w-4 shrink-0" aria-hidden={true} />
      <div className="min-w-0 flex-1">
        {title ? <p className="font-medium">{title}</p> : null}
        <div>{children}</div>
      </div>
    </div>
  );
}
