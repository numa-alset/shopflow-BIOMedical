import { useEffect, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { RefreshCw, ScrollText, Search } from "lucide-react";
import { manage } from "../api/endpoints";
import type { AuditEntry } from "../api/types";
import { useAuth } from "../auth";
import { DetailList, Drawer, EmptyState, ErrorState, LoadingState, PageHeading, Pagination } from "../components/ui";
import { apiErrorMessage } from "../lib/errors";
import { formatDate, timeAgo } from "../lib/format";
import { keys } from "../lib/queries";
import { useUrlFilters } from "../lib/useUrlFilters";

const PAGE_SIZE = 30;

export function AuditLogPage() {
  const { canManage } = useAuth();
  const { values, set, page, setPage } = useUrlFilters({ search: "", entity_type: "", after: "", before: "" });
  const [searchDraft, setSearchDraft] = useState(values.search);
  const [open, setOpen] = useState<AuditEntry | null>(null);
  useEffect(() => {
    const timer = window.setTimeout(() => { if (searchDraft !== values.search) set({ search: searchDraft }); }, 350);
    return () => window.clearTimeout(timer);
  }, [searchDraft, values.search, set]);

  const params = { search: values.search, entity_type: values.entity_type, created_after: values.after, created_before: values.before, page, page_size: PAGE_SIZE };
  const list = useQuery({ queryKey: keys.audit(params), queryFn: () => manage.auditLog(params), placeholderData: keepPreviousData, enabled: canManage });

  if (!canManage) {
    return (
      <>
        <PageHeading eyebrow="COMPLIANCE" title="Audit log" description="Who changed what, and when." />
        <section className="panel"><EmptyState icon={ScrollText} message="The audit log is only visible to shop owners and admins." /></section>
      </>
    );
  }

  const rows = list.data?.results ?? [];
  return (
    <>
      <PageHeading eyebrow="COMPLIANCE" title="Audit log" description="Every write action in ShopFlow: replays, routing changes, minimum stock, connection and sync actions.">
        <button className="button button-secondary" onClick={() => void list.refetch()}><RefreshCw size={16} /> Refresh</button>
      </PageHeading>
      <section className="panel list-panel">
        <div className="list-toolbar">
          <div><h2>Entries <span className="count-badge">{list.data?.count ?? 0}</span></h2><p>Secrets are masked before they are stored</p></div>
          <div className="toolbar-filters">
            <input className="filter-select" aria-label="Entity type" placeholder="Entity type, e.g. shop" value={values.entity_type} onChange={(event) => set({ entity_type: event.target.value.trim() })} />
            <label className="date-filter">From<input type="date" value={values.after} onChange={(event) => set({ after: event.target.value })} /></label>
            <label className="date-filter">To<input type="date" value={values.before} onChange={(event) => set({ before: event.target.value })} /></label>
            <label className="table-search"><Search size={15} /><input value={searchDraft} onChange={(event) => setSearchDraft(event.target.value)} placeholder="Search actor or action..." /></label>
          </div>
        </div>
        {list.isLoading ? <LoadingState label="Loading audit log..." /> : list.isError ? <ErrorState message={apiErrorMessage(list.error)} onRetry={() => void list.refetch()} /> : rows.length === 0 ? <EmptyState icon={ScrollText} message="No audit entries match these filters." /> : (
          <div className="table-scroll"><table className={list.isPlaceholderData ? "is-stale" : ""}>
            <thead><tr><th>WHEN</th><th>ACTOR</th><th>ACTION</th><th>ENTITY</th><th>CHANGES</th><th>IP</th></tr></thead>
            <tbody>{rows.map((entry) => (
              <tr key={entry.id} className="clickable-row" onClick={() => setOpen(entry)}>
                <td><span className="strong">{formatDate(entry.created_at, true)}</span><small className="cell-subtitle">{timeAgo(entry.created_at)}</small></td>
                <td>{entry.actor_label}</td>
                <td className="mono strong">{entry.action}</td>
                <td className="mono">{entry.entity_type}{entry.entity_id && <span className="muted-text"> #{entry.entity_id}</span>}</td>
                <td className="error-cell plain">{summarizeChanges(entry) || <span className="muted-text">—</span>}</td>
                <td className="mono muted-text">{entry.ip ?? "—"}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
        <Pagination page={page} pageSize={PAGE_SIZE} count={list.data?.count ?? 0} onPage={setPage} />
      </section>

      <Drawer open={open !== null} onClose={() => setOpen(null)} title={open?.action ?? ""} subtitle={open && <span>{open.actor_label} · {formatDate(open.created_at, true)}</span>}>
        {open && (
          <>
            <DetailList rows={[
              ["Entity", `${open.entity_type}${open.entity_id ? ` #${open.entity_id}` : ""}`],
              ["Actor", open.actor_label],
              ["IP address", open.ip ?? "—"],
              ["Request ID", open.request_id ? <span className="mono small">{open.request_id}</span> : "—"],
            ]} />
            <h3 className="drawer-section">Changes</h3>
            <ChangeTable entry={open} />
          </>
        )}
      </Drawer>
    </>
  );
}

function changedKeys(entry: AuditEntry) {
  const keysSet = new Set([...Object.keys(entry.before ?? {}), ...Object.keys(entry.after ?? {})]);
  return [...keysSet].filter((key) => JSON.stringify(entry.before?.[key]) !== JSON.stringify(entry.after?.[key]));
}

const show = (value: unknown) => value === undefined ? "—" : value === null ? "null" : typeof value === "object" ? JSON.stringify(value) : String(value);

function summarizeChanges(entry: AuditEntry) {
  return changedKeys(entry).slice(0, 2).map((key) => `${key}: ${show(entry.before?.[key])} → ${show(entry.after?.[key])}`).join(" · ");
}

function ChangeTable({ entry }: { entry: AuditEntry }) {
  const changed = changedKeys(entry);
  if (!changed.length) return <p className="muted-paragraph">No field changes were recorded for this action.</p>;
  return (
    <table className="change-table">
      <thead><tr><th>FIELD</th><th>BEFORE</th><th>AFTER</th></tr></thead>
      <tbody>{changed.map((key) => (
        <tr key={key}><td className="mono">{key}</td><td className="mono before">{show(entry.before?.[key])}</td><td className="mono after">{show(entry.after?.[key])}</td></tr>
      ))}</tbody>
    </table>
  );
}
