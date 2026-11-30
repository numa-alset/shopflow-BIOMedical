import axios, { type AxiosError, type InternalAxiosRequestConfig } from "axios";
import type { InventoryVariant, Order, Paginated, Product, Shop, ShopifyConnection } from "./types";

const ACCESS_KEY = "shopflow.access";
const REFRESH_KEY = "shopflow.refresh";
const SHOP_KEY = "shopflow.shopId";

// Tokens live in sessionStorage: they survive reloads but not a closed tab.
export const session = {
  get access() { return sessionStorage.getItem(ACCESS_KEY); },
  get refresh() { return sessionStorage.getItem(REFRESH_KEY); },
  get shopId() { return sessionStorage.getItem(SHOP_KEY); },
  setTokens(access: string, refresh?: string) {
    sessionStorage.setItem(ACCESS_KEY, access);
    if (refresh) sessionStorage.setItem(REFRESH_KEY, refresh);
  },
  setShop(id: number) { sessionStorage.setItem(SHOP_KEY, String(id)); },
  clear() { [ACCESS_KEY, REFRESH_KEY, SHOP_KEY].forEach((key) => sessionStorage.removeItem(key)); },
};

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL ?? "/api",
  timeout: 15000,
  headers: { Accept: "application/json" },
});

// Fired when the session cannot be recovered so the UI can show the login page.
export const AUTH_EXPIRED_EVENT = "shopflow:auth-expired";

api.interceptors.request.use((config) => {
  const token = session.access;
  if (token) config.headers.Authorization = `Bearer ${token}`;
  const isShopScoped = !config.url?.startsWith("/auth/") && config.url !== "/shops/";
  if (isShopScoped && session.shopId) {
    config.params = { shop_id: session.shopId, ...config.params };
  }
  return config;
});

let refreshing: Promise<string> | null = null;

async function refreshAccessToken(): Promise<string> {
  const refresh = session.refresh;
  if (!refresh) throw new Error("No refresh token");
  const { data } = await axios.post<{ access: string; refresh?: string }>(
    `${api.defaults.baseURL}/auth/token/refresh/`,
    { refresh },
  );
  session.setTokens(data.access, data.refresh);
  return data.access;
}

api.interceptors.response.use(undefined, async (error: AxiosError) => {
  const original = error.config as (InternalAxiosRequestConfig & { _retried?: boolean }) | undefined;
  const isAuthCall = original?.url?.startsWith("/auth/");
  if (error.response?.status !== 401 || !original || original._retried || isAuthCall) {
    throw error;
  }
  original._retried = true;
  try {
    refreshing ??= refreshAccessToken().finally(() => { refreshing = null; });
    const token = await refreshing;
    original.headers.Authorization = `Bearer ${token}`;
    return api(original);
  } catch {
    session.clear();
    window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT));
    throw error;
  }
});

export async function login(username: string, password: string): Promise<void> {
  const { data } = await api.post<{ access: string; refresh: string }>("/auth/login/", { username, password });
  session.setTokens(data.access, data.refresh);
}

export async function fetchShops(): Promise<Shop[]> {
  const { data } = await api.get<Shop[]>("/shops/");
  return data;
}

// The dashboard shows complete lists, so walk every page (max page size 200).
async function fetchAll<T>(url: string): Promise<T[]> {
  const results: T[] = [];
  let page = 1;
  for (;;) {
    const { data } = await api.get<Paginated<T>>(url, { params: { page, page_size: 200 } });
    results.push(...data.results);
    if (!data.next) return results;
    page += 1;
  }
}

export const fetchProducts = () => fetchAll<Product>("/products/");
export const fetchOrders = () => fetchAll<Order>("/orders/");
export const fetchVariants = () => fetchAll<InventoryVariant>("/products/variants/");

export async function testShopifyConnection(): Promise<ShopifyConnection> {
  const { data } = await api.post<ShopifyConnection>("/shopify/test-connection/");
  return data;
}
