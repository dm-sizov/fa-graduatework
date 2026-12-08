import { useId, type InputHTMLAttributes } from "react";

export interface InputProps extends InputHTMLAttributes<HTMLInputElement> {
  label?: string;
  error?: string;
  hint?: string;
}

export function Input({
  id,
  label,
  error,
  hint,
  className = "",
  ...rest
}: InputProps) {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const errorId = `${inputId}-error`;
  const hintId = `${inputId}-hint`;

  const describedByParts: string[] = [];
  if (error) {
    describedByParts.push(errorId);
  }
  if (hint) {
    describedByParts.push(hintId);
  }
  const describedBy =
    describedByParts.length > 0 ? describedByParts.join(" ") : undefined;

  const stateClasses = error
    ? "border-clinical-urgent-border focus:border-clinical-urgent-text focus:ring-clinical-urgent-border/40"
    : "border-border-strong focus:border-accent focus:ring-accent/20";

  return (
    <div className="w-full">
      {label ? (
        <label
          htmlFor={inputId}
          className="mb-1.5 block text-sm font-medium text-ink"
        >
          {label}
        </label>
      ) : null}
      <input
        id={inputId}
        aria-invalid={Boolean(error)}
        aria-describedby={describedBy}
        className={`block h-10 w-full rounded-md border bg-surface px-3 py-[9px] text-sm leading-5 text-ink placeholder:text-ink-muted transition-colors focus:outline-none focus:ring-2 disabled:cursor-not-allowed disabled:bg-surface-subtle disabled:text-ink-muted ${stateClasses} ${className}`.trim()}
        {...rest}
      />
      {error ? (
        <p id={errorId} role="alert" className="mt-1.5 text-xs text-clinical-urgent-text">
          {error}
        </p>
      ) : null}
      {hint ? (
        <p id={hintId} className="mt-1.5 text-xs text-ink-muted">
          {hint}
        </p>
      ) : null}
    </div>
  );
}
