import { useMemo } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Activity, ArrowRight, Bell, CheckCircle2, CircleAlert, Package, ShoppingBag } from "lucide-react";
import { fetchOrders, fetchProducts, fetchVariants, manage } from "../api/endpoints";
import type { Order } from "../api/types";
import { OrdersTable, ProductGlyph } from "../components/catalog";
import { EmptyState, ErrorState, LoadingState, MetricCard, PageHeading } from "../components/ui";
import { formatCurrency, formatPercent, timeAgo } from "../lib/format";
import { keys, useActiveAlerts, useEventStats, useShopStatus } from "../lib/queries";

export function OverviewPage() {
  const products = useQuery({ queryKey: ["products"], queryFn: fetchProducts });
  const orders = useQuery({ queryKey: ["orders"], queryFn: fetchOrders });
  const variants = useQuery({ queryKey: ["variants"], queryFn: fetchVariants });
  const alerts = useActiveAlerts();

  const loading = products.isLoading || orders.isLoading || variants.isLoading;
  const error = products.isError || orders.isError || variants.isError;
  if (loading) return <LoadingState />;
  if (error) return <ErrorState onRetry={() => { void products.refetch(); void orders.refetch(); void variants.refetch(); }} />;

  const orderRows = orders.data ?? [];
  const variantRows = variants.data ?? [];
  const inventoryCount = variantRows.reduce((total, item) => total + item.inventory_quantity, 0);
  const activeOrders = orderRows.filter((order) => order.status === "pending" || order.status === "confirmed").length;
  const hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const alertRows = alerts.data?.results ?? [];

  return (
    <>
      <PageHeading eyebrow={`${new Intl.DateTimeFormat("en", { weekday: "long" }).format(new Date()).toUpperCase()}, YOUR STORE AT A GLANCE`} title={`${greeting}, welcome back`} description="Here’s what’s happening with your store and its sync today.">
        <Link to="/inventory" className="button button-primary"><Activity size={16} /> Check inventory</Link>
      </PageHeading>
      <section className="metrics-grid">
        <MetricCard label="Total products" value={(products.data?.length ?? 0).toLocaleString()} note={`${variantRows.length} product variants`} icon={Package} tone="mint" />
        <MetricCard label="Inventory on hand" value={inventoryCount.toLocaleString()} note="Units across all variants" icon={Activity} tone="purple" />
        <MetricCard label="Open orders" value={activeOrders.toLocaleString()} note={`${orderRows.length} total orders`} icon={ShoppingBag} tone="peach" />
        <MetricCard label="Active stock alerts" value={(alerts.data?.count ?? 0).toLocaleString()} note="Low or out of stock" icon={Bell} tone="yellow" change={alerts.data?.count ? `${alerts.data.count} open` : undefined} />
      </section>
      <OperationsHealth />
      <div className="dashboard-grid">
        <section className="panel revenue-panel">
          <div className="panel-heading"><div><h2>Revenue overview</h2><p>Order revenue over the last 7 days, cancelled orders excluded</p></div></div>
          <RevenueChart orders={orderRows} />
        </section>
        <section className="panel alerts-panel">
          <div className="panel-heading"><div><h2>Stock alerts</h2><p>Variants below their minimum</p></div><Link to="/alerts" className="text-link">View all <ArrowRight size={14} /></Link></div>
          {alerts.isLoading ? <LoadingState label="Loading alerts..." /> : alertRows.length === 0 ? <EmptyState message="You're all stocked up. Nice work!" /> : (
            <div className="alert-list">{alertRows.slice(0, 4).map((alert, index) => (
              <div className="alert-row" key={alert.id}>
                <ProductGlyph name={alert.product_name} index={index} />
                <div className="alert-copy"><strong>{alert.product_name}</strong><span>{alert.variant_sku || "No SKU"} · {alert.kind === "out_of_stock" ? "Out of stock" : alert.kind === "oversold" ? `Oversold (${alert.quantity_at_trigger})` : `Below minimum of ${alert.threshold}`} · {timeAgo(alert.triggered_at)}</span></div>
                <span className={`stock-count ${alert.current_quantity <= 0 ? "stock-zero" : ""}`}>{alert.current_quantity}<small> left</small></span>
              </div>
            ))}</div>
          )}
        </section>
      </div>
      <section className="panel orders-panel">
        <div className="panel-heading"><div><h2>Recent orders</h2><p>Keep track of your latest activity</p></div><Link to="/orders" className="text-link">All orders <ArrowRight size={14} /></Link></div>
        <OrdersTable orders={orderRows.slice(0, 5)} />
      </section>
    </>
  );
}

/** One row of cards that says whether the sync pipeline needs a person. */
function OperationsHealth() {
  const stats = useEventStats();
  const shop = useShopStatus();
  const lastRun = useQuery({ queryKey: keys.runs({ page_size: 1 }), queryFn: () => manage.runs({ page_size: 1 }) });
  const failedNotifications = useQuery({
    queryKey: keys.notifications({ status: "failed", page_size: 1 }),
    queryFn: () => manage.notifications({ status: "failed", page_size: 1 }),
  });

  const dead = stats.data?.by_status.dead ?? 0;
  const retrying = stats.data?.by_status.retry ?? 0;
  const run = lastRun.data?.results[0];
  const subs = shop.data?.subscriptions;
  const failed = failedNotifications.data?.count ?? 0;

  const cards = [
    {
      to: "/events", title: "Webhooks",
      ok: dead === 0,
      value: stats.isLoading ? "…" : dead === 0 ? "Flowing" : `${dead} dead`,
      note: stats.data ? `${retrying} retrying · ${formatPercent(stats.data.failure_rate)} failure rate` : "Loading…",
    },
    {
      to: "/shop", title: "Shopify connection",
      ok: shop.data?.connection_status === "connected" && subs?.healthy !== false,
      value: shop.isLoading ? "…"
        : shop.data?.connection_status === "error" ? "Error"
        : shop.data?.connection_status !== "connected" ? "Disconnected"
        : subs?.healthy === false ? "Webhooks incomplete" : "Connected",
      note: subs ? `${subs.active} of ${subs.required} webhook topics active` : "Loading…",
    },
    {
      to: "/reconciliation", title: "Reconciliation",
      ok: !run || run.status !== "failed",
      value: lastRun.isLoading ? "…" : run ? (run.status === "succeeded" ? "Last run OK" : run.status === "running" ? "Running" : "Last run failed") : "No runs yet",
      note: run ? `${timeAgo(run.started_at)} · ${run.variants_fixed} fixed` : "Runs nightly at 02:30 UTC",
    },
    {
      to: "/notifications?status=failed", title: "Notifications",
      ok: failed === 0,
      value: failedNotifications.isLoading ? "…" : failed === 0 ? "Delivering" : `${failed} failed`,
      note: "Slack and e-mail alerts",
    },
  ];

  return (
    <section className="health-grid" aria-label="Operations health">
      {cards.map((card) => (
        <Link key={card.title} to={card.to} className={`health-card ${card.ok ? "ok" : "bad"}`}>
          {card.ok ? <CheckCircle2 size={18} /> : <CircleAlert size={18} />}
          <div><small>{card.title}</small><strong>{card.value}</strong><span>{card.note}</span></div>
          <ArrowRight size={14} className="health-arrow" />
        </Link>
      ))}
    </section>
  );
}

function RevenueChart({ orders }: { orders: Order[] }) {
  const chart = useMemo(() => {
    const days = Array.from({ length: 7 }, (_, index) => {
      const date = new Date();
      date.setDate(date.getDate() - (6 - index));
      date.setHours(0, 0, 0, 0);
      return { date, total: 0 };
    });
    orders.forEach((order) => {
      if (order.status === "cancelled") return;
      const created = new Date(order.shopify_created_at);
      created.setHours(0, 0, 0, 0);
      const day = days.find((entry) => entry.date.getTime() === created.getTime());
      if (day) day.total += Number(order.total) || 0;
    });
    const max = Math.max(...days.map((day) => day.total), 1);
    const coords = days.map((day, index) => [20 + index * (960 / 6), 170 - (day.total / max) * 140] as const);
    return { days, max, coords, total: days.reduce((sum, day) => sum + day.total, 0) };
  }, [orders]);
  const line = chart.coords.map(([x, y]) => `${x},${y}`).join(" ");
  return (
    <div className="chart-wrap">
      <div className="chart-summary"><strong>{formatCurrency(chart.total)}</strong><span className="chart-up">7-day total</span></div>
      <div className="chart-area">
        <div className="chart-y-labels"><span>{formatCurrency(chart.max)}</span><span>{formatCurrency(chart.max / 2)}</span><span>{formatCurrency(0)}</span></div>
        <svg className="revenue-chart" viewBox="0 0 1000 180" preserveAspectRatio="none" role="img" aria-label={`Revenue over the last seven days: ${formatCurrency(chart.total)}`}>
          <defs><linearGradient id="chartFill" x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stopColor="#31a58a" stopOpacity=".2" /><stop offset="100%" stopColor="#31a58a" stopOpacity="0" /></linearGradient></defs>
          {[30, 100, 170].map((y) => <line key={y} x1="0" x2="1000" y1={y} y2={y} className="chart-grid" />)}
          <polygon points={`20,170 ${line} 980,170`} fill="url(#chartFill)" />
          <polyline points={line} className="chart-line" vectorEffect="non-scaling-stroke" />
          {chart.coords.map(([x, y], index) => <circle key={index} cx={x} cy={y} r="4.5" className="chart-point" vectorEffect="non-scaling-stroke"><title>{`${chart.days[index].date.toDateString()}: ${formatCurrency(chart.days[index].total)}`}</title></circle>)}
        </svg>
      </div>
      <div className="chart-x-labels">{chart.days.map((day) => <span key={day.date.toISOString()}>{new Intl.DateTimeFormat("en", { weekday: "short" }).format(day.date)}</span>)}</div>
    </div>
  );
}
