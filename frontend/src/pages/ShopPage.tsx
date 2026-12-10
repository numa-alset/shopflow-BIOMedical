import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, CircleHelp, KeyRound, PlugZap, RefreshCw, Unplug, Webhook } from "lucide-react";
import { manage } from "../api/endpoints";
import { useAuth } from "../auth";
import { useToast } from "../components/toast";
import { ConfirmDialog, EmptyState, ErrorState, LoadingState, PageHeading, ReadOnlyHint, StatusPill } from "../components/ui";
import { apiErrorMessage, httpStatus } from "../lib/errors";
import { formatDate, timeAgo } from "../lib/format";
import { keys, useShopStatus } from "../lib/queries";

export function ShopPage() {
  const { canManage } = useAuth();
  const toast = useToast();
  const queryClient = useQueryClient();
  const shop = useShopStatus();
  const subscriptions = useQuery({ queryKey: keys.subscriptions, queryFn: manage.subscriptions });
  const [confirmDisconnect, setConfirmDisconnect] = useState(false);

  const refreshShop = () => {
    void queryClient.invalidateQueries({ queryKey: keys.shop });
    void queryClient.invalidateQueries({ queryKey: ["shops"] });
  };

  const test = useMutation({
    mutationFn: manage.testConnection,
    onSuccess: () => { toast.success("Shopify answered. The connection works."); refreshShop(); },
    onError: (error) => { toast.error(apiErrorMessage(error, "The connection test failed.")); refreshShop(); },
  });

  const disconnect = useMutation({
    mutationFn: manage.disconnect,
    onSuccess: () => { toast.success("Disconnected. The stored access token was deleted."); setConfirmDisconnect(false); refreshShop(); },
    onError: (error) => { toast.error(apiErrorMessage(error)); setConfirmDisconnect(false); },
  });

  const sync = useMutation({
    mutationFn: manage.syncSubscriptions,
    onSuccess: (result) => {
      toast.success(result.health.healthy ? "Webhook subscriptions are in sync." : "Sync finished, but some topics still need attention.");
      void queryClient.invalidateQueries({ queryKey: keys.subscriptions });
      void queryClient.invalidateQueries({ queryKey: keys.shop });
    },
    onError: (error) => {
      const status = httpStatus(error);
      toast.error(status === 503 ? "The public webhook URL (SHOPIFY_WEBHOOK_BASE_URL) is not configured on the backend." : status === 502 ? "Shopify rejected the request. Try again later." : apiErrorMessage(error));
    },
  });

  if (shop.isLoading) return <LoadingState />;
  if (shop.isError || !shop.data) return <ErrorState message={apiErrorMessage(shop.error)} onRetry={() => void shop.refetch()} />;
  const data = shop.data;
  const health = data.subscriptions;
  const statusText = data.connection_status === "connected" ? "Connected" : data.connection_status === "error" ? "Connection error" : "Disconnected";

  return (
    <>
      <PageHeading eyebrow="INTEGRATION" title="Shop connection" description="How ShopFlow talks to your Shopify store, and the webhooks Shopify sends back." />

      <section className="panel settings-panel">
        <div className="settings-title"><span className="shopify-mark">S</span><div><h2>{data.name}</h2><p>{data.domain}</p></div></div>
        <div className="settings-connection">
          <span className={`connection-indicator ${data.connection_status === "connected" ? "connected" : "disconnected"}`} />
          <div>
            <strong>{statusText}</strong>
            <p>{data.last_error || (data.last_checked_at ? `Last checked ${timeAgo(data.last_checked_at)} (${formatDate(data.last_checked_at, true)})` : "Not checked yet")}</p>
          </div>
          {canManage ? (
            <div className="button-row">
              <button className="button button-primary" disabled={test.isPending} onClick={() => test.mutate()}>{test.isPending ? <span className="button-spinner" /> : <Activity size={16} />}{test.isPending ? "Testing..." : "Test connection"}</button>
              <button className="button button-danger-outline" disabled={!data.has_access_token || disconnect.isPending} title={data.has_access_token ? undefined : "No access token is stored"} onClick={() => setConfirmDisconnect(true)}><Unplug size={16} /> Disconnect</button>
            </div>
          ) : <ReadOnlyHint />}
        </div>
        <div className="connection-facts">
          <span><KeyRound size={14} /> Access token: <strong>{data.has_access_token ? "stored, encrypted" : "none yet"}</strong></span>
          <span><PlugZap size={14} /> Shop: <strong>{data.is_active ? "active" : "inactive"}</strong></span>
        </div>
        <div className="settings-footnote"><CircleHelp size={15} /><span>Credentials (client ID and secret) are set on the backend and never shown here. A new token is requested automatically on the next Shopify call.</span></div>
      </section>

      <section className="panel list-panel">
        <div className="list-toolbar">
          <div>
            <h2>Webhook subscriptions <StatusPill status={health.healthy ? "healthy" : "error"} label={health.healthy ? "healthy" : "needs attention"} /></h2>
            <p>{health.active} of {health.required} required topics active{health.missing ? ` · ${health.missing} missing` : ""}{health.error ? ` · ${health.error} with errors` : ""}. Synced nightly at 03:15 UTC.</p>
          </div>
          {canManage ? (
            <button className="button button-secondary" disabled={sync.isPending} onClick={() => sync.mutate()}>{sync.isPending ? <span className="spinner spinner-small" /> : <RefreshCw size={16} />} Sync now</button>
          ) : <ReadOnlyHint />}
        </div>
        {subscriptions.isLoading ? <LoadingState label="Loading subscriptions..." /> : subscriptions.isError ? <ErrorState message={apiErrorMessage(subscriptions.error)} onRetry={() => void subscriptions.refetch()} /> : !subscriptions.data?.length ? (
          <EmptyState icon={Webhook} message="No subscriptions yet. Run a sync to create them in Shopify." />
        ) : (
          <div className="table-scroll"><table>
            <thead><tr><th>TOPIC</th><th>STATUS</th><th>CALLBACK URL</th><th>LAST SYNCED</th><th>LAST ERROR</th></tr></thead>
            <tbody>{subscriptions.data.map((subscription) => (
              <tr key={subscription.id}>
                <td className="mono strong">{subscription.topic}</td>
                <td><StatusPill status={subscription.status} /></td>
                <td className="mono url-cell" title={subscription.callback_url}>{subscription.callback_url}</td>
                <td className="date-cell" title={formatDate(subscription.last_synced_at, true)}>{timeAgo(subscription.last_synced_at)}</td>
                <td className="error-cell" title={subscription.last_error}>{subscription.last_error || <span className="muted-text">—</span>}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>

      <ConfirmDialog open={confirmDisconnect} danger title="Disconnect from Shopify?" confirmLabel="Disconnect" pending={disconnect.isPending}
        body={<p>The stored access token is deleted and the shop is marked disconnected. Data that was already synced stays. Reconciliation can't run until a connection test succeeds again, which requests a new token and re-syncs the webhook subscriptions. The action is recorded in the audit log.</p>}
        onConfirm={() => disconnect.mutate()} onCancel={() => setConfirmDisconnect(false)} />
    </>
  );
}
