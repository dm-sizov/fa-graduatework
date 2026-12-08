import type { HTMLAttributes } from "react";

export type CardProps = HTMLAttributes<HTMLDivElement>;
export type CardHeaderProps = HTMLAttributes<HTMLDivElement>;
export type CardTitleProps = HTMLAttributes<HTMLHeadingElement>;
export type CardDescriptionProps = HTMLAttributes<HTMLParagraphElement>;
export type CardContentProps = HTMLAttributes<HTMLDivElement>;
export type CardFooterProps = HTMLAttributes<HTMLDivElement>;

export function Card({ className = "", ...rest }: CardProps) {
  return (
    <div
      className={`min-w-0 max-w-full rounded-lg border border-border bg-surface shadow-xs ${className}`.trim()}
      {...rest}
    />
  );
}

export function CardHeader({ className = "", ...rest }: CardHeaderProps) {
  return (
    <div
      className={`px-6 py-4 border-b border-border ${className}`.trim()}
      {...rest}
    />
  );
}

export function CardTitle({ className = "", ...rest }: CardTitleProps) {
  return (
    <h2
      className={`text-base font-semibold tracking-tight text-ink ${className}`.trim()}
      {...rest}
    />
  );
}

export function CardDescription({
  className = "",
  ...rest
}: CardDescriptionProps) {
  return (
    <p
      className={`mt-1 text-sm text-ink-secondary ${className}`.trim()}
      {...rest}
    />
  );
}

export function CardContent({ className = "", ...rest }: CardContentProps) {
  return (
    <div
      className={`min-w-0 max-w-full px-6 py-5 ${className}`.trim()}
      {...rest}
    />
  );
}

export function CardFooter({ className = "", ...rest }: CardFooterProps) {
  return (
    <div
      className={`px-6 py-4 border-t border-border bg-canvas/50 rounded-b-lg flex items-center justify-end gap-3 ${className}`.trim()}
      {...rest}
    />
  );
}
