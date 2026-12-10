import { useQuery } from "@tanstack/react-query";
import { manage } from "../api/endpoints";

/** Query keys for the management API. Everything under "manage" is shop-scoped. */
export const keys = {
  shop: ["manage", "shop"] as const,
  eventStats: (filters: object = {}) => ["manage", "events", "stats", filters] as const,
  events: (filters: object) => ["manage", "events", "list", filters] as const,
  event: (id: number) => ["manage", "events", "detail", id] as const,
  notifications: (filters: object) => ["manage", "notifications", "list", filters] as const,
  routes: ["manage", "notifications", "routes"] as const,
  subscriptions: ["manage", "subscriptions"] as const,
  alerts: (filters: object) => ["manage", "alerts", filters] as const,
  runs: (filters: object) => ["manage", "runs", filters] as const,
  audit: (filters: object) => ["manage", "audit", filters] as const,
};

// Badges in the shell refresh every minute; pages poll faster where it matters.
const BADGE_REFRESH = 60_000;

export function useShopStatus() {
  return useQuery({ queryKey: keys.shop, queryFn: manage.shop, refetchInterval: BADGE_REFRESH });
}

export function useEventStats() {
  return useQuery({ queryKey: keys.eventStats(), queryFn: () => manage.eventStats(), refetchInterval: BADGE_REFRESH });
}

export function useActiveAlerts() {
  return useQuery({
    queryKey: keys.alerts({ status: "active", page_size: 5 }),
    queryFn: () => manage.alerts({ status: "active", page_size: 5 }),
    refetchInterval: BADGE_REFRESH,
  });
}
