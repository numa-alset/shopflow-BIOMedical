import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, CircleHelp, KeyRound, PackageSearch, PlugZap, RefreshCw, ShoppingBag, Store, Unplug, Webhook } from "lucide-react";
import { manage } from "../api/endpoints";
import { useAuth } from "../auth";
import { AddStoreForm } from "../components/AddStoreForm";
import { useToast } from "../components/toast";
import { ConfirmDialog, EmptyState, ErrorState, LoadingState, PageHeading, ReadOnlyHint, StatusPill } from "../components/ui";
import { apiErrorMessage, httpStatus } from "../lib/errors";
import { formatDate, timeAgo } from "../lib/format";
import { keys, useShopStatus } from "../lib/queries";

export function ShopPage() {
  const { canManage, canAddShops, selectShop } = useAuth();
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

  const syncCatalog = useMutation({
    mutationFn: manage.syncCatalog,
    onSuccess: () => toast.success("Catalog sync queued. Products and stock update in the next minutes."),
    onError: (error) => toast.error(httpStatus(error) === 409 ? "Test the connection first: the shop is not connected." : apiErrorMessage(error)),
  });

  const syncOrders = useMutation({
    mutationFn: manage.syncOrders,
    onSuccess: () => toast.success("Order sync queued. Orders update in the next minutes."),
    onError: (error) => toast.error(httpStatus(error) === 409 ? "Test the connection first: the shop is not connected." : apiErrorMessage(error)),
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

      <section className="panel settings-panel">
        <div className="list-toolbar">
          <div>
            <h2><PackageSearch size={16} /> Catalog</h2>
            <p>Products and stock come from Shopify through webhooks. A full sync also runs every night at 01:45 UTC and after each (re)connection, so missed webhooks are caught up.</p>
          </div>
          {canManage ? (
            <button className="button button-secondary" disabled={syncCatalog.isPending || data.connection_status !== "connected"} title={data.connection_status === "connected" ? undefined : "Test the connection first"} onClick={() => syncCatalog.mutate()}>{syncCatalog.isPending ? <span className="spinner spinner-small" /> : <RefreshCw size={16} />} Sync catalog now</button>
          ) : <ReadOnlyHint />}
        </div>
      </section>

      <section className="panel settings-panel">
        <div className="list-toolbar">
          <div>
            <h2><ShoppingBag size={16} /> Orders</h2>
            <p>New orders and every later change (payment, fulfillment, cancellation) come from Shopify through webhooks. A full sync also runs every night at 02:10 UTC and after each (re)connection. Shopify shares the last 60 days unless the app has the read_all_orders scope.</p>
          </div>
          {canManage ? (
            <button className="button button-secondary" disabled={syncOrders.isPending || data.connection_status !== "connected"} title={data.connection_status === "connected" ? undefined : "Test the connection first"} onClick={() => syncOrders.mutate()}>{syncOrders.isPending ? <span className="spinner spinner-small" /> : <RefreshCw size={16} />} Sync orders now</button>
          ) : <ReadOnlyHint />}
        </div>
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

      {canAddShops && (
        <section className="panel settings-panel">
          <div className="settings-title"><span className="shopify-mark"><Store size={18} /></span><div><h2>Add another store</h2><p>Stores of the same Shopify organization share the app credentials. Switch between stores with the shop selector.</p></div></div>
          <AddStoreForm onAdded={(result) => {
            if (result.catalog_sync_queued) toast.success(`${result.shop.name} is connected. The first catalog and order sync is running.`);
            else toast.error(`${result.shop.name} was added, but the connection failed: ${result.connection_error || "unknown error"}. Install the app on the store, then test the connection.`);
            selectShop(result.shop.id);
          }} />
        </section>
      )}

      <ConfirmDialog open={confirmDisconnect} danger title="Disconnect from Shopify?" confirmLabel="Disconnect" pending={disconnect.isPending}
        body={<p>The stored access token is deleted and the shop is marked disconnected. Data that was already synced stays. Reconciliation can't run until a connection test succeeds again, which requests a new token and re-syncs the webhook subscriptions. The action is recorded in the audit log.</p>}
        onConfirm={() => disconnect.mutate()} onCancel={() => setConfirmDisconnect(false)} />
    </>
  );
}
