/**
 * API types. Most come straight from the OpenAPI schema (`npm run api:generate`);
 * a few are narrowed here where the schema is looser than the real response.
 */
import type { components } from "./schema";

type Schemas = components["schemas"];

export interface Paginated<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

// ---------------------------------------------------------------- catalog
export type ProductVariant = Schemas["ProductVariant"];
export type StockStatus = ProductVariant["stock_status"];
export type CurrentUser = Schemas["CurrentUser"];
export type ShopCreated = Schemas["ShopCreated"];
export type Product = Omit<Schemas["Product"], "variants"> & { variants: ProductVariant[] };
export type Order = Schemas["Order"];
export type OrderStatus = Order["status"];

export type Role = "owner" | "admin" | "staff";
export type ConnectionStatus = "connected" | "disconnected" | "error";

export interface Shop {
  id: number;
  name: string;
  domain: string;
  role: Role;
  connection_status: ConnectionStatus;
  last_checked_at: string | null;
}

export interface ShopifyConnection {
  connected: boolean;
  shop?: Record<string, unknown>;
  error?: string;
}

// ---------------------------------------------------------------- management (V2-19)
export type WebhookEvent = Schemas["WebhookEventList"];
export type WebhookEventDetail = Schemas["WebhookEventDetail"];
export type WebhookEventStatus = Schemas["WebhookEventStatusEnum"];

export interface WebhookEventStats {
  total: number;
  by_status: Record<WebhookEventStatus, number>;
  failure_rate: number | null;
}

export interface ReplayResult {
  replayed: number[];
  skipped: number[];
}

export type Notification = Omit<Schemas["Notification"], "recipients" | "context"> & {
  recipients: string[];
  context: Record<string, unknown>;
};
export type NotificationStatus = Schemas["NotificationStatusEnum"];
export type NotificationRoute = Schemas["NotificationRoute"];
export type EventType = Schemas["EventTypeEnum"];
export type Severity = Schemas["SeverityEnum"];
export type Channel = Schemas["ChannelEnum"];

export type WebhookSubscription = Schemas["WebhookSubscription"];

export interface SubscriptionHealth {
  active: number;
  missing: number;
  error: number;
  required: number;
  healthy: boolean;
}

export type InventoryAlert = Schemas["Alert"];

export type ReconciliationRun = Omit<Schemas["ReconciliationRun"], "triggered_by"> & {
  triggered_by: string | null;
};

export interface ShopStatus {
  id: number;
  name: string;
  domain: string;
  is_active: boolean;
  connection_status: ConnectionStatus;
  last_checked_at: string | null;
  last_error: string;
  has_access_token: boolean;
  subscriptions: SubscriptionHealth;
}

export type AuditEntry = Omit<Schemas["AuditLog"], "before" | "after"> & {
  before: Record<string, unknown> | null;
  after: Record<string, unknown> | null;
};
