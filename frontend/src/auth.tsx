import { createContext, useCallback, useContext, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { Activity } from "lucide-react";
import { AUTH_EXPIRED_EVENT, session } from "./api/client";
import { fetchMe, fetchShops, login } from "./api/endpoints";
import { AddStoreForm } from "./components/AddStoreForm";
import type { Shop } from "./api/types";

interface AuthState {
  shops: Shop[];
  activeShop: Shop;
  /** Owners and admins run write actions; staff members only read. */
  canManage: boolean;
  /** Staff accounts can add stores of the organization (V2-37). */
  canAddShops: boolean;
  selectShop: (id: number) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthState | null>(null);

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthGate>");
  return value;
}

/** Shows the login page until the user is authenticated and has an active shop. */
export function AuthGate({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [signedIn, setSignedIn] = useState(Boolean(session.access));
  const [shopId, setShopId] = useState(session.shopId);

  const logout = useCallback(() => {
    session.clear();
    queryClient.clear();
    setShopId(null);
    setSignedIn(false);
  }, [queryClient]);

  useEffect(() => {
    window.addEventListener(AUTH_EXPIRED_EVENT, logout);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, logout);
  }, [logout]);

  const shops = useQuery({ queryKey: ["shops"], queryFn: fetchShops, enabled: signedIn });
  const me = useQuery({ queryKey: ["shops", "me"], queryFn: fetchMe, enabled: signedIn, staleTime: 5 * 60_000 });
  const canAddShops = Boolean(me.data?.can_add_shops);

  const selectShop = useCallback((id: number) => {
    session.setShop(id);
    setShopId(String(id));
    // Every cached list belongs to the previous shop.
    void queryClient.invalidateQueries({ predicate: (query) => query.queryKey[0] !== "shops" });
  }, [queryClient]);

  // Auto-select when the user has exactly one shop, or the saved one disappeared.
  useEffect(() => {
    const list = shops.data;
    if (!list?.length) return;
    if (!list.some((shop) => String(shop.id) === shopId)) selectShop(list[0].id);
  }, [shops.data, shopId, selectShop]);

  if (!signedIn) return <LoginPage onSuccess={() => setSignedIn(true)} />;
  if (shops.isLoading) return <div className="auth-screen"><span className="spinner" /></div>;
  if (shops.isError) return <div className="auth-screen"><p>Could not load your shops.</p><button className="button button-secondary" onClick={logout}>Sign out</button></div>;

  const activeShop = shops.data?.find((shop) => String(shop.id) === shopId);
  if (!shops.data?.length) {
    return (
      <div className="auth-screen">
        <div className="auth-card">
          <h1>{canAddShops ? "Add your first store" : "No shop access yet"}</h1>
          {canAddShops ? (
            <AddStoreForm onAdded={(result) => selectShop(result.shop.id)} />
          ) : (
            <p>Your account is not a member of any active shop. Ask an administrator to add you in Django admin.</p>
          )}
          <button className="button button-secondary" onClick={logout}>Sign out</button>
        </div>
      </div>
    );
  }
  if (!activeShop) return <div className="auth-screen"><span className="spinner" /></div>;

  return (
    <AuthContext.Provider value={{ shops: shops.data, activeShop, canManage: activeShop.role !== "staff", canAddShops, selectShop, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

function LoginPage({ onSuccess }: { onSuccess: () => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      await login(username, password);
      onSuccess();
    } catch (err) {
      const status = axios.isAxiosError(err) ? err.response?.status : undefined;
      setError(status === 401 ? "Incorrect username or password." : status === 429 ? "Too many attempts. Try again later." : "Could not reach the server.");
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="auth-screen">
      <form className="auth-card" onSubmit={submit}>
        <span className="brand-mark"><Activity size={20} strokeWidth={2.5} /></span>
        <h1>Sign in to shopflow</h1>
        <label>Username<input autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        {error && <p className="auth-error" role="alert">{error}</p>}
        <button className="button button-primary" type="submit" disabled={pending}>{pending ? "Signing in..." : "Sign in"}</button>
      </form>
    </div>
  );
}
