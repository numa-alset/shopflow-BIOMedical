export function formatCurrency(value: string | number, currency = "EUR") {
  return new Intl.NumberFormat("en", { style: "currency", currency, maximumFractionDigits: 2 }).format(Number(value) || 0);
}

export function formatDate(value: string | null | undefined, withTime = false) {
  if (!value) return "—";
  return new Intl.DateTimeFormat(
    "en",
    withTime
      ? { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" }
      : { month: "short", day: "numeric", year: "numeric" },
  ).format(new Date(value));
}

const relative = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
const STEPS: [Intl.RelativeTimeFormatUnit, number][] = [
  ["second", 60], ["minute", 60], ["hour", 24], ["day", 30], ["month", 12], ["year", Infinity],
];

/** "3 minutes ago", "in 40 seconds". */
export function timeAgo(value: string | null | undefined) {
  if (!value) return "—";
  let amount = (new Date(value).getTime() - Date.now()) / 1000;
  for (const [unit, size] of STEPS) {
    if (Math.abs(amount) < size) return relative.format(Math.round(amount), unit);
    amount /= size;
  }
  return formatDate(value);
}

export function formatDuration(ms: number | null | undefined) {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${ms} ms`;
  const seconds = ms / 1000;
  return seconds < 60 ? `${seconds.toFixed(1)} s` : `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`;
}

export function formatPercent(rate: number | null | undefined) {
  if (rate === null || rate === undefined) return "—";
  return `${(rate * 100).toFixed(rate < 0.1 ? 1 : 0)}%`;
}

export function humanize(value: string) {
  const text = value.replaceAll("_", " ").replaceAll(".", " · ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export const EVENT_TYPE_LABELS: Record<string, string> = {
  "stock_alert.opened": "Low / out of stock",
  "stock_alert.resolved": "Stock back to normal",
  "webhook_event.dead": "Webhook failed permanently",
  "shop.connection_error": "Shopify connection error",
  "shop.uninstalled": "App uninstalled",
  "reconciliation.attention": "Reconciliation needs attention",
};

export const WEBHOOK_TOPICS = [
  "orders/create",
  "orders/updated",
  "orders/delete",
  "products/create",
  "products/update",
  "products/delete",
  "inventory_levels/update",
  "app/uninstalled",
  "customers/data_request",
  "customers/redact",
  "shop/redact",
];

/** Order number from a Shopify GID or plain id. */
export function orderNumber(shopifyId: string) {
  return shopifyId.split("/").filter(Boolean).pop() || shopifyId;
}
