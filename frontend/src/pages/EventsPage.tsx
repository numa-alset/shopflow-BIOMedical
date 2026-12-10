import { useEffect, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, RotateCcw, Search, Webhook } from "lucide-react";
import { manage } from "../api/endpoints";
import { useAuth } from "../auth";
import { useToast } from "../components/toast";
import {
  ConfirmDialog, DetailList, Drawer, EmptyState, ErrorState, ErrorText, FilterTabs, JsonBlock,
  LoadingState, PageHeading, Pagination, ReadOnlyHint, StatCard, StatusPill,
} from "../components/ui";
import { apiErrorMessage } from "../lib/errors";
import { formatDate, formatPercent, timeAgo, WEBHOOK_TOPICS } from "../lib/format";
import { keys } from "../lib/queries";
import { useUrlFilters } from "../lib/useUrlFilters";

const PAGE_SIZE = 25;
type StatusFilter = "" | "dead" | "retry" | "pending,processing" | "succeeded";

type ReplayRequest = { kind: "ids"; ids: number[] } | { kind: "all"; topic: string };

export function EventsPage() {
  const { canManage } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { values, set, page, setPage } = useUrlFilters({ status: "", topic: "", search: "", after: "", before: "" });
  const [searchDraft, setSearchDraft] = useState(values.search);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [openId, setOpenId] = useState<number | null>(null);
  const [confirm, setConfirm] = useState<ReplayRequest | null>(null);

  // Debounce the search box into the URL.
  useEffect(() => {
    const timer = window.setTimeout(() => { if (searchDraft !== values.search) set({ search: searchDraft }); }, 350);
    return () => window.clearTimeout(timer);
  }, [searchDraft, values.search, set]);

  const filterParams = { topic: values.topic, received_after: values.after, received_before: values.before };
  const listParams = { ...filterParams, status: values.status, search: values.search, page, page_size: PAGE_SIZE };
  const list = useQuery({
    queryKey: keys.events(listParams),
    queryFn: () => manage.events(listParams),
    placeholderData: keepPreviousData,
    refetchInterval: 15_000,
  });
  // Stats follow topic and dates but not the status tab, so the tab counts stay visible.
  const stats = useQuery({ queryKey: keys.eventStats(filterParams), queryFn: () => manage.eventStats(filterParams), refetchInterval: 15_000 });

  useEffect(() => setSelected(new Set()), [values.status, values.topic, values.search, values.after, values.before, page]);

  const replay = useMutation({
    mutationFn: (request: ReplayRequest) => request.kind === "ids"
      ? manage.replayEvents({ ids: request.ids })
      : manage.replayEvents({ all_dead: true, ...(request.topic ? { topic: request.topic } : {}) }),
    onSuccess: (result) => {
      const skipped = result.skipped.length ? ` ${result.skipped.length} skipped (no longer dead).` : "";
      toast.success(`${result.replayed.length} ${result.replayed.length === 1 ? "event" : "events"} queued for replay.${skipped}`);
      setSelected(new Set());
      setConfirm(null);
      void queryClient.invalidateQueries({ queryKey: ["manage", "events"] });
    },
    onError: (error) => { toast.error(apiErrorMessage(error)); setConfirm(null); },
  });

  const by = stats.data?.by_status;
  const dead = by?.dead ?? 0;
  const rows = list.data?.results ?? [];
  const deadOnPage = rows.filter((row) => row.status === "dead");
  const allDeadSelected = deadOnPage.length > 0 && deadOnPage.every((row) => selected.has(row.id));

  function toggle(id: number) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }

  return (
    <>
      <PageHeading eyebrow="SYNC PIPELINE" title="Webhook events" description="Every Shopify webhook ShopFlow received, with retries and the dead-letter queue.">
        <button className="button button-secondary" onClick={() => { void list.refetch(); void stats.refetch(); }}><RefreshCw size={16} /> Refresh</button>
        {canManage && dead > 0 && (
          <button className="button button-primary" onClick={() => setConfirm({ kind: "all", topic: values.topic })}>
            <RotateCcw size={16} /> Replay all dead{values.topic ? ` (${values.topic})` : ""}
          </button>
        )}
      </PageHeading>

      <section className="stats-grid">
        <StatCard label="Received" value={by ? stats.data!.total.toLocaleString() : "—"} note={values.topic || values.after || values.before ? "Matching the filters" : "All time"} />
        <StatCard label="Succeeded" value={by?.succeeded.toLocaleString() ?? "—"} tone="success" />
        <StatCard label="In progress" value={by ? (by.pending + by.processing + by.retry).toLocaleString() : "—"} note={by ? `${by.retry} waiting to retry` : undefined} />
        <StatCard label="Dead" value={by ? dead.toLocaleString() : "—"} note="Need a replay or a fix" tone={dead ? "danger" : undefined} />
        <StatCard label="Failure rate" value={formatPercent(stats.data?.failure_rate)} note="Dead ÷ finished" tone={(stats.data?.failure_rate ?? 0) > 0.05 ? "warning" : undefined} />
      </section>

      <section className="panel list-panel">
        <div className="list-toolbar">
          <div><h2>Events <span className="count-badge">{list.data?.count ?? 0}</span></h2><p>Refreshes every 15 seconds · newest first</p></div>
          <div className="toolbar-filters">
            <select className="filter-select" aria-label="Topic" value={values.topic} onChange={(event) => set({ topic: event.target.value })}>
              <option value="">All topics</option>
              {WEBHOOK_TOPICS.map((topic) => <option key={topic} value={topic}>{topic}</option>)}
            </select>
            <label className="date-filter">From<input type="date" value={values.after} max={values.before || undefined} onChange={(event) => set({ after: event.target.value })} /></label>
            <label className="date-filter">To<input type="date" value={values.before} min={values.after || undefined} onChange={(event) => set({ before: event.target.value })} /></label>
            <label className="table-search"><Search size={15} /><input value={searchDraft} onChange={(event) => setSearchDraft(event.target.value)} placeholder="Search webhook ID..." /></label>
          </div>
        </div>
        <FilterTabs<StatusFilter> label="Status" value={values.status as StatusFilter} onChange={(status) => set({ status })} options={[
          ["", "All", stats.data?.total],
          ["dead", "Dead", by?.dead],
          ["retry", "Retrying", by?.retry],
          ["pending,processing", "Queued", by ? by.pending + by.processing : undefined],
          ["succeeded", "Succeeded", by?.succeeded],
        ]} />

        {canManage && selected.size > 0 && (
          <div className="bulk-bar">
            <span>{selected.size} selected</span>
            <button className="button button-primary button-small" onClick={() => setConfirm({ kind: "ids", ids: [...selected] })}><RotateCcw size={14} /> Replay selected</button>
            <button className="button button-secondary button-small" onClick={() => setSelected(new Set())}>Clear</button>
          </div>
        )}

        {list.isLoading ? <LoadingState label="Loading events..." /> : list.isError ? <ErrorState message={apiErrorMessage(list.error)} onRetry={() => void list.refetch()} /> : rows.length === 0 ? (
          <EmptyState icon={Webhook} message={values.status === "dead" ? "No dead events. Every webhook was processed." : "No events match these filters."} />
        ) : (
          <div className="table-scroll">
            <table className={list.isPlaceholderData ? "is-stale" : ""}>
              <thead><tr>
                {canManage && <th className="check-cell"><input type="checkbox" aria-label="Select all dead events on this page" checked={allDeadSelected} disabled={!deadOnPage.length}
                  onChange={() => setSelected(allDeadSelected ? new Set() : new Set(deadOnPage.map((row) => row.id)))} /></th>}
                <th>WEBHOOK</th><th>TOPIC</th><th>STATUS</th><th>ATTEMPTS</th><th>RECEIVED</th><th>LAST ERROR</th><th className="align-right">ACTION</th>
              </tr></thead>
              <tbody>{rows.map((event) => (
                <tr key={event.id} className="clickable-row" onClick={() => setOpenId(event.id)}>
                  {canManage && <td className="check-cell" onClick={(clickEvent) => clickEvent.stopPropagation()}>
                    <input type="checkbox" aria-label={`Select ${event.webhook_id}`} disabled={event.status !== "dead"} checked={selected.has(event.id)} onChange={() => toggle(event.id)} />
                  </td>}
                  <td><span className="mono strong">{event.webhook_id}</span><small className="cell-subtitle">#{event.id}</small></td>
                  <td className="mono">{event.topic}</td>
                  <td><StatusPill status={event.status} label={event.status === "retry" ? "retrying" : undefined} />{event.status === "retry" && event.next_attempt_at && <small className="cell-subtitle">{new Date(event.next_attempt_at) <= new Date() ? "retry due now" : `next ${timeAgo(event.next_attempt_at)}`}</small>}</td>
                  <td>{event.attempts}</td>
                  <td className="date-cell" title={formatDate(event.received_at, true)}>{timeAgo(event.received_at)}</td>
                  <td className="error-cell" title={event.last_error}>{event.last_error || <span className="muted-text">—</span>}</td>
                  <td className="align-right" onClick={(clickEvent) => clickEvent.stopPropagation()}>
                    {event.status === "dead" && canManage && <button className="button button-secondary button-small" onClick={() => setConfirm({ kind: "ids", ids: [event.id] })}><RotateCcw size={13} /> Replay</button>}
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
        <Pagination page={page} pageSize={PAGE_SIZE} count={list.data?.count ?? 0} onPage={setPage} />
      </section>

      <EventDrawer id={openId} onClose={() => setOpenId(null)} onReplay={(id) => setConfirm({ kind: "ids", ids: [id] })} />

      <ConfirmDialog
        open={confirm !== null}
        title={confirm?.kind === "all" ? "Replay all dead events?" : confirm && confirm.ids.length > 1 ? `Replay ${confirm.ids.length} events?` : "Replay this event?"}
        body={<p>
          {confirm?.kind === "all"
            ? <>Every dead event{confirm.topic ? <> for <code>{confirm.topic}</code></> : ""} goes back to <strong>pending</strong> and is processed again (at most 500 per run).</>
            : <>The {confirm && confirm.ids.length > 1 ? "events go" : "event goes"} back to <strong>pending</strong> and {confirm && confirm.ids.length > 1 ? "are" : "is"} processed again with the stored payload.</>}
          {" "}Processing is idempotent, so a replay never applies the same change twice. The replay is recorded in the audit log.
        </p>}
        confirmLabel="Replay"
        pending={replay.isPending}
        onConfirm={() => confirm && replay.mutate(confirm)}
        onCancel={() => setConfirm(null)}
      />
    </>
  );
}

function EventDrawer({ id, onClose, onReplay }: { id: number | null; onClose: () => void; onReplay: (id: number) => void }) {
  const { canManage } = useAuth();
  const detail = useQuery({ queryKey: keys.event(id ?? 0), queryFn: () => manage.event(id!), enabled: id !== null });
  const event = detail.data;
  return (
    <Drawer open={id !== null} onClose={onClose} title={event?.webhook_id ?? "Webhook event"}
      subtitle={event && <><StatusPill status={event.status} /> <span className="mono">{event.topic}</span></>}
      footer={event?.status === "dead" ? (canManage
        ? <button className="button button-primary" onClick={() => onReplay(event.id)}><RotateCcw size={15} /> Replay event</button>
        : <ReadOnlyHint text="Only owners and admins can replay events" />) : undefined}>
      {detail.isLoading ? <LoadingState label="Loading event..." /> : detail.isError ? <ErrorState message={apiErrorMessage(detail.error)} onRetry={() => void detail.refetch()} /> : event && (
        <>
          {event.last_error && <ErrorText><strong>Last error</strong>{event.last_error}</ErrorText>}
          <DetailList rows={[
            ["Event ID", `#${event.id}`],
            ["Shop domain", event.shop_domain],
            ["Attempts", event.attempts],
            ["Triggered in Shopify", formatDate(event.triggered_at, true)],
            ["Received", formatDate(event.received_at, true)],
            ["Last attempt started", formatDate(event.started_at, true)],
            ["Processed", formatDate(event.processed_at, true)],
            ["Next attempt", event.next_attempt_at ? `${formatDate(event.next_attempt_at, true)} (${timeAgo(event.next_attempt_at)})` : "—"],
            ["Correlation ID", <span className="mono small">{event.correlation_id}</span>],
          ]} />
          <h3 className="drawer-section">Payload</h3>
          {event.payload ? <JsonBlock value={event.payload} /> : <p className="muted-paragraph">The payload can hold customer data, so only owners and admins see it.</p>}
        </>
      )}
    </Drawer>
  );
}
