import type {
  HTMLAttributes,
  TableHTMLAttributes,
  TdHTMLAttributes,
  ThHTMLAttributes,
} from "react";

export type TableProps = TableHTMLAttributes<HTMLTableElement>;
export type TableHeadProps = HTMLAttributes<HTMLTableSectionElement>;
export type TableBodyProps = HTMLAttributes<HTMLTableSectionElement>;
export type TableRowProps = HTMLAttributes<HTMLTableRowElement>;
export type TableHeaderCellProps = ThHTMLAttributes<HTMLTableCellElement>;
export type TableCellProps = TdHTMLAttributes<HTMLTableCellElement>;

export function Table({ className = "", ...rest }: TableProps) {
  return (
    <div className="relative min-w-0 w-full max-w-full overflow-x-auto rounded-lg border border-border bg-surface">
      <table
        className={`w-full border-collapse text-left ${className}`.trim()}
        {...rest}
      />
    </div>
  );
}

export function TableHead({ className = "", ...rest }: TableHeadProps) {
  return (
    <thead
      className={`border-b border-border [&_tr]:border-t-0 [&_tr]:hover:bg-transparent ${className}`.trim()}
      {...rest}
    />
  );
}

export function TableBody({ className = "", ...rest }: TableBodyProps) {
  return <tbody className={className} {...rest} />;
}

export function TableRow({ className = "", ...rest }: TableRowProps) {
  return (
    <tr
      className={`border-t border-border transition-colors hover:bg-canvas/70 ${className}`.trim()}
      {...rest}
    />
  );
}

export function TableHeaderCell({
  className = "",
  ...rest
}: TableHeaderCellProps) {
  return (
    <th
      className={`bg-surface-subtle px-4 py-2.5 text-left text-xs font-medium uppercase tracking-wider text-ink-secondary ${className}`.trim()}
      {...rest}
    />
  );
}

export function TableCell({ className = "", ...rest }: TableCellProps) {
  return (
    <td
      className={`px-4 py-3 align-middle text-sm text-ink ${className}`.trim()}
      {...rest}
    />
  );
}
