import { useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BellRing, Mail, MessageSquare, RefreshCw, Send } from "lucide-react";
import { manage } from "../api/endpoints";
import type { Notification, NotificationRoute, Severity } from "../api/types";
import { useAuth } from "../auth";
import { useToast } from "../components/toast";
import {
  DetailList, Drawer, EmptyState, ErrorState, ErrorText, FilterTabs, JsonBlock, LoadingState,
  PageHeading, Pagination, ReadOnlyHint, StatusPill, Toggle,
} from "../components/ui";
import { apiErrorMessage } from "../lib/errors";
import { EVENT_TYPE_LABELS, formatDate, timeAgo } from "../lib/format";
import { keys } from "../lib/queries";
import { useUrlFilters } from "../lib/useUrlFilters";

const PAGE_SIZE = 25;
const SEVERITIES: Severity[] = ["info", "warning", "critical"];

export function NotificationsPage() {
  const { values, set } = useUrlFilters({ view: "feed" });
  return (
    <>
      <PageHeading eyebrow="ALERTING" title="Notifications" description="Slack and e-mail messages ShopFlow sent about stock, webhooks, the connection and reconciliation." />
      <FilterTabs label="View" value={values.view as "feed" | "routing"} onChange={(view) => set({ view })} options={[["feed", "Sent messages"], ["routing", "Routing rules"]]} />
      {values.view === "routing" ? <RoutingPanel /> : <FeedPanel />}
    </>
  );
}

function ChannelLabel({ channel }: { channel: string }) {
  return <span className="channel-label">{channel === "slack" ? <MessageSquare size={13} /> : <Mail size={13} />}{channel === "slack" ? "Slack" : "E-mail"}</span>;
}

function FeedPanel() {
  const { canManage } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const { values, set, page, setPage } = useUrlFilters({ view: "feed", status: "", channel: "", severity: "", event_type: "" });
  const [open, setOpen] = useState<Notification | null>(null);
  const params = { status: values.status, channel: values.channel, severity: values.severity, event_type: values.event_type, page, page_size: PAGE_SIZE };
  const list = useQuery({ queryKey: keys.notifications(params), queryFn: () => manage.notifications(params), placeholderData: keepPreviousData, refetchInterval: 30_000 });

  const resend = useMutation({
    mutationFn: (id: number) => manage.resendNotification(id),
    onSuccess: (notification) => {
      toast.success(`“${notification.title}” queued to send again.`);
      setOpen((current) => current && current.id === notification.id ? notification : current);
      void queryClient.invalidateQueries({ queryKey: ["manage", "notifications"] });
    },
    onError: (error) => toast.error(apiErrorMessage(error)),
  });

  const rows = list.data?.results ?? [];
  const canResend = (notification: Notification) => notification.status === "failed" || notification.status === "skipped";

  return (
    <section className="panel list-panel">
      <div className="list-toolbar">
        <div><h2>Messages <span className="count-badge">{list.data?.count ?? 0}</span></h2><p>Newest first · failed and skipped messages can be sent again</p></div>
        <div className="toolbar-filters">
          <select className="filter-select" aria-label="Status" value={values.status} onChange={(event) => set({ status: event.target.value })}>
            <option value="">All statuses</option><option value="sent">Sent</option><option value="pending">Pending</option><option value="failed">Failed</option><option value="skipped">Skipped</option>
          </select>
          <select className="filter-select" aria-label="Channel" value={values.channel} onChange={(event) => set({ channel: event.target.value })}>
            <option value="">All channels</option><option value="slack">Slack</option><option value="email">E-mail</option>
          </select>
          <select className="filter-select" aria-label="Severity" value={values.severity} onChange={(event) => set({ severity: event.target.value })}>
            <option value="">All severities</option>{SEVERITIES.map((severity) => <option key={severity} value={severity}>{severity}</option>)}
          </select>
          <select className="filter-select" aria-label="Event type" value={values.event_type} onChange={(event) => set({ event_type: event.target.value })}>
            <option value="">All events</option>{Object.entries(EVENT_TYPE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <button className="icon-button" aria-label="Refresh" onClick={() => void list.refetch()}><RefreshCw size={16} /></button>
        </div>
      </div>
      {list.isLoading ? <LoadingState label="Loading notifications..." /> : list.isError ? <ErrorState message={apiErrorMessage(list.error)} onRetry={() => void list.refetch()} /> : rows.length === 0 ? <EmptyState icon={BellRing} message="No notifications match these filters." /> : (
        <div className="table-scroll"><table className={list.isPlaceholderData ? "is-stale" : ""}>
          <thead><tr><th>MESSAGE</th><th>SEVERITY</th><th>CHANNEL</th><th>STATUS</th><th>CREATED</th><th>LAST ERROR</th><th className="align-right">ACTION</th></tr></thead>
          <tbody>{rows.map((notification) => (
            <tr key={notification.id} className="clickable-row" onClick={() => setOpen(notification)}>
              <td><strong className="cell-title">{notification.title}</strong><small className="cell-subtitle">{EVENT_TYPE_LABELS[notification.event_type] ?? notification.event_type}</small></td>
              <td><StatusPill status={notification.severity} /></td>
              <td><ChannelLabel channel={notification.channel} /></td>
              <td><StatusPill status={notification.status} />{notification.attempts > 1 && <small className="cell-subtitle">{notification.attempts} attempts</small>}</td>
              <td className="date-cell" title={formatDate(notification.created_at, true)}>{timeAgo(notification.created_at)}</td>
              <td className="error-cell" title={notification.last_error}>{notification.last_error || <span className="muted-text">—</span>}</td>
              <td className="align-right" onClick={(event) => event.stopPropagation()}>
                {canResend(notification) && canManage && <button className="button button-secondary button-small" disabled={resend.isPending && resend.variables === notification.id} onClick={() => resend.mutate(notification.id)}><Send size={13} /> Resend</button>}
              </td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
      <Pagination page={page} pageSize={PAGE_SIZE} count={list.data?.count ?? 0} onPage={setPage} />

      <Drawer open={open !== null} onClose={() => setOpen(null)} title={open?.title ?? ""}
        subtitle={open && <><StatusPill status={open.status} /> <ChannelLabel channel={open.channel} /></>}
        footer={open && canResend(open) ? (canManage
          ? <button className="button button-primary" disabled={resend.isPending} onClick={() => resend.mutate(open.id)}>{resend.isPending ? <span className="button-spinner" /> : <Send size={15} />} Send again</button>
          : <ReadOnlyHint />) : undefined}>
        {open && (
          <>
            {open.last_error && <ErrorText><strong>Last error</strong>{open.last_error}</ErrorText>}
            <DetailList rows={[
              ["Event", EVENT_TYPE_LABELS[open.event_type] ?? open.event_type],
              ["Severity", <StatusPill status={open.severity} />],
              ["Recipients", open.recipients.length ? open.recipients.join(", ") : open.channel === "slack" ? "Slack channel" : "None"],
              ["Attempts", open.attempts],
              ["Created", formatDate(open.created_at, true)],
              ["Sent", formatDate(open.sent_at, true)],
              ["Next attempt", formatDate(open.next_attempt_at, true)],
            ]} />
            <h3 className="drawer-section">Message</h3>
            <p className="message-body">{open.body || <span className="muted-text">No body</span>}</p>
            {Object.keys(open.context).length > 0 && <><h3 className="drawer-section">Context</h3><JsonBlock value={open.context} /></>}
          </>
        )}
      </Drawer>
    </section>
  );
}

function RoutingPanel() {
  const { canManage } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const routes = useQuery({ queryKey: keys.routes, queryFn: manage.routes });

  const update = useMutation({
    mutationFn: manage.updateRoute,
    onMutate: async (route) => {
      await queryClient.cancelQueries({ queryKey: keys.routes });
      const previous = queryClient.getQueryData<NotificationRoute[]>(keys.routes);
      queryClient.setQueryData<NotificationRoute[]>(keys.routes, (list) => list?.map((item) => item.event_type === route.event_type ? { ...item, ...route, is_default: false } : item));
      return { previous };
    },
    onSuccess: (route) => toast.success(`Routing saved for “${EVENT_TYPE_LABELS[route.event_type] ?? route.event_type}”.`),
    onError: (error, _route, context) => {
      if (context?.previous) queryClient.setQueryData(keys.routes, context.previous);
      toast.error(apiErrorMessage(error));
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: keys.routes }),
  });

  const change = (route: NotificationRoute, patch: Partial<NotificationRoute>) => update.mutate({
    event_type: route.event_type, slack_enabled: route.slack_enabled, email_enabled: route.email_enabled, email_min_severity: route.email_min_severity, ...patch,
  });

  return (
    <section className="panel list-panel">
      <div className="list-toolbar">
        <div><h2>Routing rules</h2><p>Which channel each event goes to. E-mail is only sent at or above the minimum severity.</p></div>
        {!canManage && <ReadOnlyHint text="Only owners and admins can change routing" />}
      </div>
      {routes.isLoading ? <LoadingState label="Loading routing..." /> : routes.isError ? <ErrorState message={apiErrorMessage(routes.error)} onRetry={() => void routes.refetch()} /> : (
        <div className="table-scroll"><table>
          <thead><tr><th>EVENT</th><th>SLACK</th><th>E-MAIL</th><th>E-MAIL FROM SEVERITY</th><th className="align-right">SOURCE</th></tr></thead>
          <tbody>{(routes.data ?? []).map((route) => (
            <tr key={route.event_type}>
              <td><strong className="cell-title">{EVENT_TYPE_LABELS[route.event_type] ?? route.event_type}</strong><small className="cell-subtitle mono">{route.event_type}</small></td>
              <td><Toggle label={`Slack for ${route.event_type}`} checked={route.slack_enabled} disabled={!canManage} onChange={(value) => change(route, { slack_enabled: value })} /></td>
              <td><Toggle label={`E-mail for ${route.event_type}`} checked={route.email_enabled} disabled={!canManage} onChange={(value) => change(route, { email_enabled: value })} /></td>
              <td>
                <select className="filter-select" aria-label={`Minimum e-mail severity for ${route.event_type}`} value={route.email_min_severity}
                  disabled={!canManage || !route.email_enabled} onChange={(event) => change(route, { email_min_severity: event.target.value as Severity })}>
                  {SEVERITIES.map((severity) => <option key={severity} value={severity}>{severity}</option>)}
                </select>
              </td>
              <td className="align-right">{route.is_default ? <span className="muted-text">Default</span> : <StatusPill status="custom" tone="info" label="custom" />}</td>
            </tr>
          ))}</tbody>
        </table></div>
      )}
    </section>
  );
}
