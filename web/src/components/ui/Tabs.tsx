export interface TabItem<T extends string> {
  value: T;
  label: string;
  count?: number;
}

export interface TabsProps<T extends string> {
  value: T;
  onChange: (next: T) => void;
  items: ReadonlyArray<TabItem<T>>;
  ariaLabel: string;
  className?: string;
}

export function Tabs<T extends string>({
  value,
  onChange,
  items,
  ariaLabel,
  className = "",
}: TabsProps<T>) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={`flex items-center gap-6 overflow-x-auto border-b border-border ${className}`.trim()}
    >
      {items.map((item) => {
        const isActive = item.value === value;
        const tabClasses = isActive
          ? "border-accent text-accent font-medium"
          : "border-transparent text-ink-secondary hover:border-border-strong hover:text-ink";
        const countClasses = isActive
          ? "bg-accent-soft text-accent"
          : "bg-surface-subtle text-ink-secondary";

        return (
          <button
            key={item.value}
            type="button"
            role="tab"
            aria-selected={isActive}
            onClick={() => onChange(item.value)}
            className={`inline-flex h-[39px] shrink-0 items-center gap-2 border-b-2 pt-0.5 text-sm leading-5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-1 ${tabClasses}`}
          >
            <span>{item.label}</span>
            {item.count !== undefined ? (
              <span
                className={`rounded px-1.5 py-0.5 text-xs font-medium tabular-nums ${countClasses}`}
              >
                {item.count}
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}
