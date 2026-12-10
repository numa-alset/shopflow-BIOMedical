import { useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import {
  Activity,
  Bell,
  BellRing,
  LayoutDashboard,
  Menu,
  Package,
  PlugZap,
  RefreshCcw,
  ScrollText,
  ShoppingBag,
  TriangleAlert,
  Webhook,
  type LucideIcon,
} from "lucide-react";
import { useAuth } from "../auth";
import { useActiveAlerts, useEventStats, useShopStatus } from "../lib/queries";

interface NavItem { label: string; to: string; icon: LucideIcon; badge?: number; badgeTone?: "danger" | "warning"; managersOnly?: boolean }

export function AppShell() {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const { shops, activeShop, selectShop, logout, canManage } = useAuth();
  const location = useLocation();
  const stats = useEventStats();
  const alerts = useActiveAlerts();
  const shop = useShopStatus();

  const dead = stats.data?.by_status.dead ?? 0;
  const activeAlerts = alerts.data?.count ?? 0;
  const connection = shop.data?.connection_status ?? activeShop.connection_status;
  const shopNeedsAttention = connection !== "connected" || shop.data?.subscriptions.healthy === false;

  const sections: { caption: string; items: NavItem[] }[] = [
    {
      caption: "WORKSPACE",
      items: [
        { label: "Overview", to: "/", icon: LayoutDashboard },
        { label: "Products", to: "/products", icon: Package },
        { label: "Inventory", to: "/inventory", icon: Activity },
        { label: "Orders", to: "/orders", icon: ShoppingBag },
      ],
    },
    {
      caption: "OPERATIONS",
      items: [
        { label: "Webhook events", to: "/events", icon: Webhook, badge: dead, badgeTone: "danger" },
        { label: "Stock alerts", to: "/alerts", icon: TriangleAlert, badge: activeAlerts, badgeTone: "warning" },
        { label: "Notifications", to: "/notifications", icon: BellRing },
        { label: "Reconciliation", to: "/reconciliation", icon: RefreshCcw },
        { label: "Shop connection", to: "/shop", icon: PlugZap, badge: shopNeedsAttention ? 1 : 0, badgeTone: "danger" },
        { label: "Audit log", to: "/audit", icon: ScrollText, managersOnly: true },
      ],
    },
  ];
  const allItems = sections.flatMap((section) => section.items);
  const title = allItems.find((item) => item.to === "/" ? location.pathname === "/" : location.pathname.startsWith(item.to))?.label ?? "Overview";

  return (
    <div className="app-shell">
      {sidebarOpen && <button className="mobile-backdrop" aria-label="Close menu" onClick={() => setSidebarOpen(false)} />}
      <aside className={`sidebar ${sidebarOpen ? "sidebar-open" : ""}`}>
        <Link className="brand" to="/" onClick={() => setSidebarOpen(false)}>
          <span className="brand-mark"><Activity size={20} strokeWidth={2.5} /></span>
          <span className="brand-name">shopflow<span>.</span></span>
        </Link>
        <div className="workspace-switcher">
          <span className="workspace-avatar">{activeShop.name.charAt(0).toUpperCase()}</span>
          <span className="workspace-copy">
            {shops.length > 1 ? (
              <select aria-label="Active shop" value={activeShop.id} onChange={(e) => selectShop(Number(e.target.value))}>
                {shops.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
              </select>
            ) : <strong>{activeShop.name}</strong>}
            <small>{activeShop.domain}</small>
          </span>
        </div>
        <div className="sidebar-scroll">
          {sections.map((section) => (
            <div key={section.caption} className="nav-section">
              <p className="nav-caption">{section.caption}</p>
              <nav className="side-nav" aria-label={section.caption.toLowerCase()}>
                {section.items.filter((item) => !item.managersOnly || canManage).map(({ label, to, icon: Icon, badge, badgeTone }) => (
                  <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => `nav-link ${isActive ? "active" : ""}`} onClick={() => setSidebarOpen(false)}>
                    <Icon size={18} strokeWidth={1.9} />
                    <span>{label}</span>
                    {badge ? <span className={`nav-badge ${badgeTone}`} aria-label={`${badge} need attention`}>{to === "/shop" ? "!" : badge}</span> : null}
                  </NavLink>
                ))}
              </nav>
            </div>
          ))}
        </div>
        <div className="sidebar-bottom">
          <div className="profile">
            <span className="profile-avatar">{activeShop.role.slice(0, 2).toUpperCase()}</span>
            <span className="profile-copy">
              <strong>{activeShop.role.charAt(0).toUpperCase() + activeShop.role.slice(1)}</strong>
              <small>{canManage ? "Can run actions" : "Read-only access"}</small>
            </span>
            <button type="button" className="button button-secondary button-small" onClick={logout}>Sign out</button>
          </div>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <button className="mobile-menu icon-button" aria-label="Open menu" onClick={() => setSidebarOpen(true)}><Menu size={20} /></button>
          <div className="breadcrumbs"><span>{activeShop.name}</span><span className="crumb-slash">/</span><strong>{title}</strong></div>
          <div className="topbar-actions">
            <Link to="/shop" className={`connection-chip ${connection}`} title="Shopify connection">
              <span className="connection-dot" />{connection === "connected" ? "Shopify connected" : connection === "error" ? "Connection error" : "Not connected"}
            </Link>
            <Link to="/alerts" className="icon-button notification-button" aria-label={activeAlerts || dead ? `${activeAlerts} active alerts, ${dead} dead events` : "No alerts"}>
              <Bell size={18} />{(activeAlerts > 0 || dead > 0) && <i />}
            </Link>
            <span className="topbar-divider" />
            <span className="today-label">{new Intl.DateTimeFormat("en", { weekday: "short", month: "short", day: "numeric" }).format(new Date())}</span>
          </div>
        </header>
        <div className="page-content"><Outlet /></div>
      </main>
    </div>
  );
}
