import { api, fetchAll, fetchPage, session, type QueryParams } from "./client";
import type {
  AuditEntry,
  CurrentUser,
  InventoryAlert,
  Notification,
  NotificationRoute,
  Order,
  Product,
  ProductVariant,
  ReconciliationRun,
  ReplayResult,
  Shop,
  ShopCreated,
  ShopifyConnection,
  ShopStatus,
  SubscriptionHealth,
  WebhookEvent,
  WebhookEventDetail,
  WebhookEventStats,
  WebhookSubscription,
} from "./types";

// ---------------------------------------------------------------- auth and shops
export async function login(username: string, password: string): Promise<void> {
  const { data } = await api.post<{ access: string; refresh: string }>("/auth/login/", { username, password });
  session.setTokens(data.access, data.refresh);
}

export async function fetchShops(): Promise<Shop[]> {
  const { data } = await api.get<Shop[]>("/shops/");
  return data;
}

export async function fetchMe(): Promise<CurrentUser> {
  const { data } = await api.get<CurrentUser>("/shops/me/");
  return data;
}

/** Add a store of our Shopify organization (staff accounts). V2-37. */
export async function createShop(body: { name: string; domain: string }): Promise<ShopCreated> {
  const { data } = await api.post<ShopCreated>("/shops/", body);
  return data;
}

// ---------------------------------------------------------------- catalog (read-only, Shopify is the source)
export const fetchProducts = () => fetchAll<Product>("/products/");
export const fetchOrders = () => fetchAll<Order>("/orders/");
export const fetchVariants = () => fetchAll<ProductVariant>("/products/variants/");

// ---------------------------------------------------------------- management API (V2-19)
const M = "/manage";

export const manage = {
  // Webhook events
  events: (params: QueryParams) => fetchPage<WebhookEvent>(`${M}/webhook-events/`, params),
  event: async (id: number) => (await api.get<WebhookEventDetail>(`${M}/webhook-events/${id}/`)).data,
  eventStats: async (params: QueryParams = {}) =>
    (await api.get<WebhookEventStats>(`${M}/webhook-events/stats/`, { params })).data,
  replayEvent: async (id: number) => (await api.post<WebhookEvent>(`${M}/webhook-events/${id}/replay/`)).data,
  replayEvents: async (body: { ids: number[] } | { all_dead: true; topic?: string }) =>
    (await api.post<ReplayResult>(`${M}/webhook-events/replay/`, body)).data,

  // Notifications
  notifications: (params: QueryParams) => fetchPage<Notification>(`${M}/notifications/`, params),
  resendNotification: async (id: number) =>
    (await api.post<Notification>(`${M}/notifications/${id}/resend/`)).data,
  routes: async () => (await api.get<NotificationRoute[]>(`${M}/notification-routes/`)).data,
  updateRoute: async (route: Pick<NotificationRoute, "event_type" | "slack_enabled" | "email_enabled" | "email_min_severity">) => {
    const { event_type, ...body } = route;
    return (await api.put<NotificationRoute>(`${M}/notification-routes/${event_type}/`, body)).data;
  },

  // Webhook subscriptions
  subscriptions: () => fetchAll<WebhookSubscription>(`${M}/webhook-subscriptions/`),
  syncSubscriptions: async () =>
    (await api.post<{ summary: Record<string, unknown>; health: SubscriptionHealth }>(`${M}/webhook-subscriptions/sync/`)).data,

  // Alerts and minimum stock
  alerts: (params: QueryParams) => fetchPage<InventoryAlert>(`${M}/alerts/`, params),
  setMinimumStock: async (variantId: number, minimum: number | null) =>
    (await api.patch<ProductVariant>(`${M}/variants/${variantId}/minimum-stock/`, { minimum_stock: minimum })).data,

  // Reconciliation
  runs: (params: QueryParams) => fetchPage<ReconciliationRun>(`${M}/reconciliation-runs/`, params),
  runReconciliation: async () => (await api.post<{ queued: boolean }>(`${M}/reconciliation-runs/run/`)).data,

  // Shop connection
  shop: async () => (await api.get<ShopStatus>(`${M}/shop/`)).data,
  testConnection: async () => (await api.post<ShopifyConnection>(`${M}/shop/test-connection/`)).data,
  disconnect: async () => (await api.post<{ connected: false }>(`${M}/shop/disconnect/`)).data,
  syncCatalog: async () => (await api.post<{ queued: boolean }>(`${M}/shop/sync-catalog/`)).data,
  syncOrders: async () => (await api.post<{ queued: boolean }>(`${M}/shop/sync-orders/`)).data,

  // Audit log (owners and admins)
  auditLog: (params: QueryParams) => fetchPage<AuditEntry>(`${M}/audit-log/`, params),
};
