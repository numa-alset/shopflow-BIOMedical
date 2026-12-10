import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarClock, Play, RefreshCcw, RefreshCw } from "lucide-react";
import { manage } from "../api/endpoints";
import type { ReconciliationRun } from "../api/types";
import { useAuth } from "../auth";
import { useToast } from "../components/toast";
import {
  ConfirmDialog, DetailList, Drawer, EmptyState, ErrorState, ErrorText, FilterTabs, LoadingState,
  PageHeading, Pagination, ReadOnlyHint, StatusPill,
} from "../components/ui";
import { apiErrorMessage } from "../lib/errors";
import { formatDate, formatDuration, timeAgo } from "../lib/format";
import { keys, useShopStatus } from "../lib/queries";
import { useUrlFilters } from "../lib/useUrlFilters";

const PAGE_SIZE = 20;

export function ReconciliationPage() {
  const { canManage } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const shop = useShopStatus();
  const { values, set, page, setPage } = useUrlFilters({ status: "" });
  const [confirm, setConfirm] = useState(false);
  const [open, setOpen] = useState<ReconciliationRun | null>(null);

  const params = { status: values.status, page, page_size: PAGE_SIZE };
  const runs = useQuery({
    queryKey: keys.runs(params),
    queryFn: () => manage.runs(params),
    placeholderData: keepPreviousData,
    // Poll quickly while a run is in progress, slowly otherwise.
    refetchInterval: (query) => query.state.data?.results.some((run) => run.status === "running") ? 3000 : 30_000,
  });

  const start = useMutation({
    mutationFn: manage.runReconciliation,
    onSuccess: () => {
      toast.success("Reconciliation queued. The run appears here when the worker starts it.");
      setConfirm(false);
      window.setTimeout(() => void queryClient.invalidateQueries({ queryKey: ["manage", "runs"] }), 1500);
      void queryClient.invalidateQueries({ queryKey: ["manage", "runs"] });
    },
    onError: (error) => { toast.error(apiErrorMessage(error)); setConfirm(false); },
  });

  const rows = runs.data?.results ?? [];
  const latest = page === 1 && !values.status ? rows[0] : undefined;
  const running = rows.some((run) => run.status === "running");
  const connected = shop.data?.connection_status === "connected";

  return (
    <>
      <PageHeading eyebrow="DATA INTEGRITY" title="Reconciliation" description="Compares local stock with Shopify and corrects drift that webhooks missed.">
        <button className="button button-secondary" onClick={() => void runs.refetch()}><RefreshCw size={16} /> Refresh</button>
        {canManage ? (
          <button className="button button-primary" disabled={running || !connected || start.isPending} title={!connected ? "Connect the shop to Shopify first" : running ? "A run is in progress" : undefined} onClick={() => setConfirm(true)}>
            {running ? <span className="button-spinner" /> : <Play size={16} />} {running ? "Running..." : "Run now"}
          </button>
        ) : <ReadOnlyHint />}
      </PageHeading>

      <section className="recon-summary">
        <div className="panel recon-card">
          <span className="settings-info-icon"><CalendarClock size={18} /></span>
          <div><small>Schedule</small><strong>Every night at 02:30 UTC</strong><span>Runs automatically on the sync queue</span></div>
        </div>
        <div className="panel recon-card">
          <span className={`settings-info-icon ${latest?.status === "failed" ? "danger" : ""}`}><RefreshCcw size={18} /></span>
          {latest ? (
            <div><small>Last run · {timeAgo(latest.started_at)}</small><strong><StatusPill status={latest.status} /> {latest.variants_checked} checked, {latest.variants_fixed} fixed</strong><span>{latest.attention_reason || latest.error || `${latest.trigger === "manual" ? `Started by ${latest.triggered_by ?? "a user"}` : "Scheduled"} · ${formatDuration(latest.duration_ms)}`}</span></div>
          ) : <div><small>Last run</small><strong>{runs.isLoading ? "…" : "No runs yet"}</strong><span>Run one now to check the catalog</span></div>}
        </div>
      </section>

      <section className="panel list-panel">
        <div className="list-toolbar"><div><h2>Run history <span className="count-badge">{runs.data?.count ?? 0}</span></h2><p>Click a run for its full breakdown</p></div></div>
        <FilterTabs label="Status" value={values.status} onChange={(status) => set({ status })} options={[["", "All"], ["succeeded", "Succeeded"], ["failed", "Failed"], ["running", "Running"]]} />
        {runs.isLoading ? <LoadingState label="Loading runs..." /> : runs.isError ? <ErrorState message={apiErrorMessage(runs.error)} onRetry={() => void runs.refetch()} /> : rows.length === 0 ? <EmptyState icon={RefreshCcw} message="No reconciliation runs yet." /> : (
          <div className="table-scroll"><table className={runs.isPlaceholderData ? "is-stale" : ""}>
            <thead><tr><th>STARTED</th><th>TRIGGER</th><th>STATUS</th><th>DURATION</th><th>CHECKED</th><th>FIXED</th><th>FAILED</th><th>UNKNOWN</th><th>NEEDS ATTENTION</th></tr></thead>
            <tbody>{rows.map((run) => (
              <tr key={run.id} className="clickable-row" onClick={() => setOpen(run)}>
                <td><span className="strong">{formatDate(run.started_at, true)}</span><small className="cell-subtitle">{timeAgo(run.started_at)}</small></td>
                <td>{run.trigger === "manual" ? <>Manual <span className="muted-text">· {run.triggered_by ?? "user"}</span></> : "Scheduled"}</td>
                <td><StatusPill status={run.status} /></td>
                <td>{formatDuration(run.duration_ms)}</td>
                <td>{run.variants_checked}</td>
                <td className={run.variants_fixed ? "strong" : ""}>{run.variants_fixed}</td>
                <td className={run.variants_failed ? "danger-text" : ""}>{run.variants_failed}</td>
                <td>{run.variants_unknown}</td>
                <td className="error-cell" title={run.attention_reason || run.error}>{run.attention_reason || run.error || <span className="muted-text">—</span>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
        <Pagination page={page} pageSize={PAGE_SIZE} count={runs.data?.count ?? 0} onPage={setPage} />
      </section>

      <Drawer open={open !== null} onClose={() => setOpen(null)} title={open ? `Run #${open.id}` : ""} subtitle={open && <><StatusPill status={open.status} /> <span>{formatDate(open.started_at, true)}</span></>}>
        {open && (
          <>
            {(open.error || open.attention_reason) && <ErrorText><strong>{open.error ? "Error" : "Needs attention"}</strong>{open.error || open.attention_reason}</ErrorText>}
            <DetailList rows={[
              ["Trigger", open.trigger === "manual" ? `Manual (${open.triggered_by ?? "user"})` : "Scheduled"],
              ["Started", formatDate(open.started_at, true)],
              ["Finished", formatDate(open.finished_at, true)],
              ["Duration", formatDuration(open.duration_ms)],
              ["Variants checked", open.variants_checked],
              ["Stock corrected", open.variants_fixed],
              ["Could not be written", open.variants_failed],
              ["Skipped (changed during run)", open.variants_skipped_recent],
              ["Unknown locally", open.variants_unknown],
              ["Products soft-deleted", open.products_soft_deleted],
              ["Variants soft-deleted", open.variants_soft_deleted],
              ["Notification sent", formatDate(open.notified_at, true)],
            ]} />
          </>
        )}
      </Drawer>

      <ConfirmDialog open={confirm} title="Run reconciliation now?" confirmLabel="Start run" pending={start.isPending}
        body={<p>ShopFlow reads every variant's stock from Shopify and corrects local values that drifted. Products deleted in Shopify are soft-deleted. It usually takes under a minute and is recorded in the audit log.</p>}
        onConfirm={() => start.mutate()} onCancel={() => setConfirm(false)} />
    </>
  );
}
