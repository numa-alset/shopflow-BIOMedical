import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { RefreshCw, Search, TriangleAlert } from "lucide-react";
import { manage } from "../api/endpoints";
import { useAuth } from "../auth";
import { MinimumStockEditor, ProductGlyph } from "../components/catalog";
import { EmptyState, ErrorState, FilterTabs, LoadingState, PageHeading, Pagination, StatCard, StatusPill } from "../components/ui";
import { apiErrorMessage } from "../lib/errors";
import { formatDate, timeAgo } from "../lib/format";
import { keys } from "../lib/queries";
import { useUrlFilters } from "../lib/useUrlFilters";

const PAGE_SIZE = 25;

export function AlertsPage() {
  const { canManage } = useAuth();
  const { values, set, page, setPage } = useUrlFilters({ status: "active", kind: "", search: "" });
  const [searchDraft, setSearchDraft] = useState(values.search);
  useEffect(() => {
    const timer = window.setTimeout(() => { if (searchDraft !== values.search) set({ search: searchDraft }); }, 350);
    return () => window.clearTimeout(timer);
  }, [searchDraft, values.search, set]);

  const params = { status: values.status === "all" ? "" : values.status, kind: values.kind, search: values.search, page, page_size: PAGE_SIZE };
  const list = useQuery({ queryKey: keys.alerts(params), queryFn: () => manage.alerts(params), placeholderData: keepPreviousData, refetchInterval: 30_000 });
  // Small count queries for the summary cards.
  const countOf = (filters: Record<string, string>) => ({ queryKey: keys.alerts({ ...filters, page_size: 1 }), queryFn: () => manage.alerts({ ...filters, page_size: 1 }) });
  const low = useQuery(countOf({ status: "active", kind: "low_stock" }));
  const out = useQuery(countOf({ status: "active", kind: "out_of_stock" }));
  const oversold = useQuery(countOf({ status: "active", kind: "oversold" }));
  const resolved = useQuery(countOf({ status: "resolved" }));

  const rows = list.data?.results ?? [];
  const showResolved = values.status !== "active";

  return (
    <>
      <PageHeading eyebrow="STOCK CONTROL" title="Stock alerts" description="Opened when a variant drops below its minimum, resolved when stock comes back.">
        <button className="button button-secondary" onClick={() => void list.refetch()}><RefreshCw size={16} /> Refresh</button>
        <Link to="/inventory?filter=not_configured" className="button button-secondary">Set minimums</Link>
      </PageHeading>
      <section className="orders-overview">
        <StatCard label="Low stock" value={low.data?.count ?? "—"} note="Active, below minimum" tone={low.data?.count ? "warning" : undefined} />
        <StatCard label="Out of stock" value={out.data?.count ?? "—"} note="Active, at zero" tone={out.data?.count ? "danger" : undefined} />
        <StatCard label="Oversold" value={oversold.data?.count ?? "—"} note="Active, below zero (always on)" tone={oversold.data?.count ? "danger" : undefined} />
        <StatCard label="Resolved" value={resolved.data?.count ?? "—"} note="Back above minimum" tone="success" />
      </section>
      <section className="panel list-panel">
        <div className="list-toolbar">
          <div><h2>Alerts <span className="count-badge">{list.data?.count ?? 0}</span></h2><p>{canManage ? "Change a minimum here to resolve or re-open an alert" : "Newest first"}</p></div>
          <div className="toolbar-filters">
            <select className="filter-select" aria-label="Kind" value={values.kind} onChange={(event) => set({ kind: event.target.value })}>
              <option value="">All kinds</option><option value="low_stock">Low stock</option><option value="out_of_stock">Out of stock</option><option value="oversold">Oversold</option>
            </select>
            <label className="table-search"><Search size={15} /><input value={searchDraft} onChange={(event) => setSearchDraft(event.target.value)} placeholder="Search SKU or product..." /></label>
          </div>
        </div>
        <FilterTabs label="Status" value={values.status} onChange={(status) => set({ status })} options={[["active", "Active"], ["resolved", "Resolved"], ["all", "All"]]} />
        {list.isLoading ? <LoadingState label="Loading alerts..." /> : list.isError ? <ErrorState message={apiErrorMessage(list.error)} onRetry={() => void list.refetch()} /> : rows.length === 0 ? (
          <EmptyState icon={TriangleAlert} message={values.status === "active" ? "No active alerts. Everything is above its minimum." : "No alerts match these filters."} />
        ) : (
          <div className="table-scroll"><table className={list.isPlaceholderData ? "is-stale" : ""}>
            <thead><tr><th>PRODUCT</th><th>KIND</th><th>STATUS</th><th>AT TRIGGER</th><th>NOW</th><th>TRIGGERED</th>{showResolved && <th>RESOLVED</th>}<th>NOTIFIED</th><th className="align-right">MINIMUM</th></tr></thead>
            <tbody>{rows.map((alert, index) => (
              <tr key={alert.id}>
                <td><div className="product-cell"><ProductGlyph name={alert.product_name} index={index} /><div><strong>{alert.product_name}</strong><small className="mono">{alert.variant_sku || "No SKU"}</small></div></div></td>
                <td><StatusPill status={alert.kind} /></td>
                <td><StatusPill status={alert.status} tone={alert.status === "active" ? "warning" : "success"} /></td>
                <td>{alert.quantity_at_trigger} <span className="muted-text">/ min {alert.threshold}</span></td>
                <td><span className={`inventory-number ${alert.current_quantity <= 0 ? "danger-text" : ""}`}>{alert.current_quantity}</span></td>
                <td className="date-cell" title={formatDate(alert.triggered_at, true)}>{timeAgo(alert.triggered_at)}</td>
                {showResolved && <td className="date-cell">{alert.resolved_at ? <span title={formatDate(alert.resolved_at, true)}>{timeAgo(alert.resolved_at)} <span className="muted-text">at {alert.quantity_at_resolution}</span></span> : "—"}</td>}
                <td className="date-cell">{alert.notified_at ? timeAgo(alert.notified_at) : <span className="muted-text">Not yet</span>}</td>
                <td className="align-right">{alert.status === "active"
                  ? <MinimumStockEditor variantId={alert.variant} value={alert.threshold} canEdit={canManage} />
                  : <span className="muted-text">{alert.threshold}</span>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
        <Pagination page={page} pageSize={PAGE_SIZE} count={list.data?.count ?? 0} onPage={setPage} />
      </section>
    </>
  );
}
