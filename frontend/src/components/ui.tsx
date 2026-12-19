import { useEffect, useId, useRef, type ReactNode } from "react";
import { ArrowDownRight, ArrowUpRight, ChevronLeft, ChevronRight, Lock, Package, X, type LucideIcon } from "lucide-react";
import { humanize } from "../lib/format";

export function PageHeading({ eyebrow, title, description, children }: {
  eyebrow?: string; title: string; description: string; children?: ReactNode;
}) {
  return (
    <div className="page-heading">
      <div>
        {eyebrow && <div className="eyebrow">{eyebrow}</div>}
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      {children && <div className="heading-actions">{children}</div>}
    </div>
  );
}

export function LoadingState({ label = "Loading your data..." }: { label?: string }) {
  return <div className="state-card" role="status"><span className="spinner" /><span>{label}</span></div>;
}

export function ErrorState({ onRetry, message }: { onRetry: () => void; message?: string }) {
  return (
    <div className="state-card error-state">
      <span className="error-mark">!</span>
      <div><strong>We couldn’t load this data</strong><p>{message ?? "Check that the backend is running, then try again."}</p></div>
      <button className="button button-secondary" onClick={onRetry}>Try again</button>
    </div>
  );
}

export function EmptyState({ message, icon: Icon = Package }: { message: string; icon?: LucideIcon }) {
  return <div className="empty-state"><Icon size={22} /><p>{message}</p></div>;
}

const TONES: Record<string, "success" | "danger" | "info" | "warning" | "neutral"> = {
  completed: "success", active: "success", succeeded: "success", sent: "success", connected: "success", resolved: "success", healthy: "success",
  cancelled: "danger", dead: "danger", failed: "danger", error: "danger", critical: "danger", out_of_stock: "danger", oversold: "danger",
  shipped: "info", processing: "info", running: "info", info: "info", confirmed: "info", manual: "info",
  pending: "warning", retry: "warning", skipped: "warning", warning: "warning", low_stock: "warning", missing: "warning", disconnected: "warning",
  scheduled: "neutral", draft: "neutral", archived: "neutral", not_tracked: "neutral",
};

export function StatusPill({ status, label, tone }: { status: string; label?: string; tone?: keyof typeof TONE_CLASSES }) {
  const resolved = tone ?? TONES[status.toLowerCase()] ?? "neutral";
  return <span className={`status-pill ${TONE_CLASSES[resolved]}`}><i />{label ?? humanize(status).toLowerCase()}</span>;
}
const TONE_CLASSES = { success: "success", danger: "danger", info: "info", warning: "warning", neutral: "neutral" } as const;

export function MetricCard({ label, value, note, change, tone, icon: Icon }: {
  label: string; value: string; note: string; change?: string; tone: string; icon: LucideIcon;
}) {
  return (
    <article className="metric-card">
      <div className="metric-top">
        <span className={`metric-icon ${tone}`}><Icon size={18} /></span>
        {change && <span className={`metric-change ${change.startsWith("-") ? "negative" : ""}`}>{change.startsWith("-") ? <ArrowDownRight size={13} /> : <ArrowUpRight size={13} />}{change}</span>}
      </div>
      <p className="metric-label">{label}</p>
      <strong className="metric-value">{value}</strong>
      <span className="metric-note">{note}</span>
    </article>
  );
}

/** Compact number card used at the top of list pages. */
export function StatCard({ label, value, note, tone }: { label: string; value: ReactNode; note?: string; tone?: "danger" | "warning" | "success" }) {
  return (
    <div className={`orders-overview-card ${tone ? `stat-${tone}` : ""}`}>
      <small>{label}</small>
      <strong>{value}</strong>
      {note && <span>{note}</span>}
    </div>
  );
}

export function FilterTabs<T extends string>({ value, options, onChange, label }: {
  value: T; options: [T, string, number?][]; onChange: (value: T) => void; label: string;
}) {
  return (
    <div className="filter-tabs" role="tablist" aria-label={label}>
      {options.map(([option, text, count]) => (
        <button key={option} role="tab" aria-selected={value === option} className={value === option ? "filter-tab selected" : "filter-tab"} onClick={() => onChange(option)}>
          {text}{count !== undefined && <span className="tab-count">{count}</span>}
        </button>
      ))}
    </div>
  );
}

export function Pagination({ page, pageSize, count, onPage }: { page: number; pageSize: number; count: number; onPage: (page: number) => void }) {
  const pages = Math.max(1, Math.ceil(count / pageSize));
  if (count <= pageSize) return null;
  const from = (page - 1) * pageSize + 1;
  const to = Math.min(page * pageSize, count);
  return (
    <div className="pagination">
      <span>{from}–{to} of {count.toLocaleString()}</span>
      <div>
        <button className="icon-button" aria-label="Previous page" disabled={page <= 1} onClick={() => onPage(page - 1)}><ChevronLeft size={16} /></button>
        <span className="page-indicator">Page {page} of {pages}</span>
        <button className="icon-button" aria-label="Next page" disabled={page >= pages} onClick={() => onPage(page + 1)}><ChevronRight size={16} /></button>
      </div>
    </div>
  );
}

export function Toggle({ checked, onChange, label, disabled }: { checked: boolean; onChange: (value: boolean) => void; label: string; disabled?: boolean }) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled}
      className={`toggle ${checked ? "on" : ""}`} onClick={() => onChange(!checked)}>
      <span />
    </button>
  );
}

/** Side panel for record details. Closes on Escape and backdrop click. */
export function Drawer({ open, title, subtitle, onClose, children, footer }: {
  open: boolean; title: string; subtitle?: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode;
}) {
  const titleId = useId();
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="overlay" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <aside className="drawer" role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <header className="drawer-header">
          <div><h2 id={titleId}>{title}</h2>{subtitle && <div className="drawer-subtitle">{subtitle}</div>}</div>
          <button className="icon-button" aria-label="Close" onClick={onClose}><X size={18} /></button>
        </header>
        <div className="drawer-body">{children}</div>
        {footer && <footer className="drawer-footer">{footer}</footer>}
      </aside>
    </div>
  );
}

/** Confirmation step for actions that change data in Shopify or the backend. */
export function ConfirmDialog({ open, title, body, confirmLabel, danger, pending, onConfirm, onCancel }: {
  open: boolean; title: string; body: ReactNode; confirmLabel: string; danger?: boolean; pending?: boolean;
  onConfirm: () => void; onCancel: () => void;
}) {
  const confirmRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    confirmRef.current?.focus();
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onCancel(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onCancel]);
  if (!open) return null;
  return (
    <div className="overlay overlay-center" onMouseDown={(event) => { if (event.target === event.currentTarget) onCancel(); }}>
      <div className="dialog" role="alertdialog" aria-modal="true" aria-label={title}>
        <h2>{title}</h2>
        <div className="dialog-body">{body}</div>
        <div className="dialog-actions">
          <button className="button button-secondary" onClick={onCancel} disabled={pending}>Cancel</button>
          <button ref={confirmRef} className={`button ${danger ? "button-danger" : "button-primary"}`} onClick={onConfirm} disabled={pending}>
            {pending && <span className="button-spinner" />}{confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

export function DetailList({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="detail-list">
      {rows.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value ?? "—"}</dd></div>)}
    </dl>
  );
}

export function JsonBlock({ value }: { value: unknown }) {
  return <pre className="json-block">{JSON.stringify(value, null, 2)}</pre>;
}

export function ErrorText({ children }: { children: ReactNode }) {
  return <div className="error-text">{children}</div>;
}

/** Shown in place of a write button for staff members. */
export function ReadOnlyHint({ text = "Only owners and admins can do this" }: { text?: string }) {
  return <span className="readonly-hint" title={text}><Lock size={12} /> Read-only</span>;
}
