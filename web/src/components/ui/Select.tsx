import { useId, type SelectHTMLAttributes } from "react";
import { ChevronDown } from "lucide-react";

export interface SelectOption {
  value: string;
  label: string;
}

export interface SelectProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label?: string;
  error?: string;
  options: ReadonlyArray<SelectOption>;
}

export function Select({
  id,
  label,
  error,
  options,
  className = "",
  ...rest
}: SelectProps) {
  const generatedId = useId();
  const selectId = id ?? generatedId;
  const errorId = `${selectId}-error`;

  const stateClasses = error
    ? "border-clinical-urgent-border focus:border-clinical-urgent-text focus:ring-clinical-urgent-border/40"
    : "border-border-strong focus:border-accent focus:ring-accent/20";

  return (
    <div className="w-full">
      {label ? (
        <label
          htmlFor={selectId}
          className="mb-1.5 block text-sm font-medium text-ink"
        >
          {label}
        </label>
      ) : null}
      <div className="relative flex items-center">
        <select
          id={selectId}
          aria-invalid={Boolean(error)}
          aria-describedby={error ? errorId : undefined}
          className={`block h-10 w-full appearance-none truncate rounded-md border bg-surface py-[9px] pl-3 pr-9 text-left text-sm leading-5 text-ink transition-colors focus:outline-none focus:ring-2 disabled:cursor-not-allowed disabled:bg-surface-subtle disabled:text-ink-muted ${stateClasses} ${className}`.trim()}
          {...rest}
        >
          {options.map((option) => (
            <option
              key={option.value}
              value={option.value}
              className="bg-surface text-ink"
            >
              {option.label}
            </option>
          ))}
        </select>
        <ChevronDown
          className="pointer-events-none absolute right-3 h-4 w-4 text-ink-muted"
          aria-hidden="true"
        />
      </div>
      {error ? (
        <p id={errorId} role="alert" className="mt-1.5 text-xs text-clinical-urgent-text">
          {error}
        </p>
      ) : null}
    </div>
  );
}
