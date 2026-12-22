import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Activity, Bell, Package, RefreshCw, Search } from "lucide-react";
import { fetchOrders, fetchProducts, fetchVariants } from "../api/endpoints";
import type { Product } from "../api/types";
import { useAuth } from "../auth";
import { MinimumStockEditor, needsAttention, OrdersTable, ProductGlyph, stockLabel, stockTone } from "../components/catalog";
import { EmptyState, ErrorState, FilterTabs, LoadingState, PageHeading, StatCard, StatusPill } from "../components/ui";
import { formatCurrency } from "../lib/format";

const matches = (text: string, search: string) => text.toLowerCase().includes(search.trim().toLowerCase());

export function ProductsPage() {
  const query = useQuery({ queryKey: ["products"], queryFn: fetchProducts });
  const [search, setSearch] = useState("");
  const products = (query.data ?? []).filter((product) => matches(`${product.name} ${product.slug} ${product.variants.map((variant) => variant.sku).join(" ")}`, search));
  return (
    <>
      <PageHeading eyebrow="YOUR CATALOG" title="Products" description="Your catalog as synced from Shopify. Products are created and edited in Shopify.">
        <button className="button button-secondary" onClick={() => void query.refetch()}><RefreshCw size={16} /> Refresh</button>
      </PageHeading>
      <section className="panel list-panel">
        <div className="list-toolbar"><div><h2>All products <span className="count-badge">{query.data?.length ?? 0}</span></h2><p>Synced catalog, kept current by webhooks and nightly reconciliation</p></div><label className="table-search"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search products or SKU..." /></label></div>
        {query.isLoading ? <LoadingState /> : query.isError ? <ErrorState onRetry={() => void query.refetch()} /> : products.length === 0 ? <EmptyState message={search ? "No products match your search." : "Your synced products will appear here."} /> : (
          <div className="table-scroll"><table><thead><tr><th>PRODUCT</th><th>STATUS</th><th>VARIANTS</th><th>INVENTORY</th><th className="align-right">PRICE FROM</th></tr></thead>
            <tbody>{products.map((product, index) => <ProductRow key={product.id} product={product} index={index} />)}</tbody></table></div>
        )}
      </section>
    </>
  );
}

function ProductRow({ product, index }: { product: Product; index: number }) {
  const count = product.variants.reduce((total, variant) => total + variant.inventory_quantity, 0);
  const price = product.variants.reduce<number | null>((lowest, variant) => {
    const amount = Number(variant.price);
    return Number.isFinite(amount) && (lowest === null || amount < lowest) ? amount : lowest;
  }, null);
  return <tr>
    <td><div className="product-cell"><ProductGlyph name={product.name} index={index} /><div><strong>{product.name}</strong><small>{product.slug}</small></div></div></td>
    <td><StatusPill status={product.status ?? "active"} /></td>
    <td>{product.variants.length} <span className="muted-text">{product.variants.length === 1 ? "variant" : "variants"}</span></td>
    <td><span className={count <= 0 ? "danger-text" : ""}>{count.toLocaleString()} units</span></td>
    <td className="align-right amount-cell">{price === null ? "—" : formatCurrency(price)}</td>
  </tr>;
}

type StockFilter = "all" | "attention" | "normal" | "not_configured";

export function InventoryPage() {
  const { canManage } = useAuth();
  const query = useQuery({ queryKey: ["variants"], queryFn: fetchVariants });
  const products = useQuery({ queryKey: ["products"], queryFn: fetchProducts });
  const [params] = useSearchParams();
  const [filter, setFilter] = useState<StockFilter>(() => {
    const initial = params.get("filter");
    return initial === "attention" || initial === "normal" || initial === "not_configured" ? initial : "all";
  });
  const [search, setSearch] = useState("");
  const productByVariant = new Map<number, Product>();
  (products.data ?? []).forEach((product) => product.variants.forEach((variant) => productByVariant.set(variant.id, product)));
  const all = query.data ?? [];
  const attention = all.filter((item) => needsAttention(item.stock_status));
  const tracked = all.filter((item) => item.inventory_tracked);
  const variants = all.filter((variant) => {
    const matchesFilter = filter === "all" || (filter === "attention" ? attention.includes(variant) : variant.stock_status === filter);
    return matchesFilter && matches(`${productByVariant.get(variant.id)?.name ?? ""} ${variant.title} ${variant.sku ?? ""}`, search);
  });
  const retry = () => { void query.refetch(); void products.refetch(); };
  return (
    <>
      <PageHeading eyebrow="STOCK CONTROL" title="Inventory" description={canManage ? "Stock levels per variant. Set a minimum to get low-stock alerts." : "Stock levels per variant."}>
        <button className="button button-secondary" onClick={retry}><RefreshCw size={16} /> Refresh</button>
      </PageHeading>
      <section className="inventory-summary">
        <div className="inventory-stat"><span className="inventory-stat-icon mint"><Package size={17} /></span><div><small>Total units</small><strong>{tracked.reduce((total, item) => total + Math.max(item.inventory_quantity, 0), 0).toLocaleString()}</strong></div></div>
        <div className="inventory-stat"><span className="inventory-stat-icon yellow"><Bell size={17} /></span><div><small>Low stock</small><strong>{all.filter((item) => item.stock_status === "low_stock").length}</strong></div></div>
        <div className="inventory-stat"><span className="inventory-stat-icon peach"><Activity size={17} /></span><div><small>Out of stock</small><strong>{all.filter((item) => item.stock_status === "out_of_stock").length}</strong></div></div>
        <div className="inventory-stat"><span className="inventory-stat-icon peach"><Activity size={17} /></span><div><small>Oversold</small><strong>{all.filter((item) => item.stock_status === "oversold").length}</strong></div></div>
      </section>
      <section className="panel list-panel">
        <div className="list-toolbar inventory-toolbar"><div><h2>Stock levels <span className="count-badge">{all.length}</span></h2><p>Quantities come from Shopify; the minimum is kept in ShopFlow</p></div><label className="table-search"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search SKU or product..." /></label></div>
        <FilterTabs label="Inventory filter" value={filter} onChange={setFilter} options={[["all", "All stock"], ["attention", "Needs attention", attention.length], ["normal", "Healthy"], ["not_configured", "No minimum set"]]} />
        {query.isLoading || products.isLoading ? <LoadingState /> : query.isError || products.isError ? <ErrorState onRetry={retry} /> : variants.length === 0 ? <EmptyState message="No inventory items match this view." /> : (
          <div className="table-scroll"><table><thead><tr><th>PRODUCT / VARIANT</th><th>SKU</th><th>STOCK STATUS</th><th>ON HAND</th><th className="align-right">MIN. STOCK</th></tr></thead>
            <tbody>{variants.map((variant, index) => {
              const product = productByVariant.get(variant.id);
              return <tr key={variant.id}>
                <td><div className="product-cell"><ProductGlyph name={product?.name ?? variant.title} index={index} /><div><strong>{product?.name ?? "Product"}</strong><small>{variant.title}</small></div></div></td>
                <td className="sku-cell">{variant.sku || "—"}</td>
                <td><span className={`stock-status ${stockTone(variant.stock_status)}`}><i />{stockLabel(variant.stock_status)}</span>{variant.inventory_policy === "CONTINUE" && <small className="cell-subtitle">keeps selling at 0</small>}</td>
                <td>{variant.inventory_tracked ? <span className={`inventory-number ${variant.inventory_quantity <= 0 ? "danger-text" : ""}`}>{variant.inventory_quantity.toLocaleString()} <small>units</small>{variant.inventory_quantity < 0 && <small className="cell-subtitle">{Math.abs(variant.inventory_quantity)} sold without stock</small>}</span> : <span className="muted-text">—</span>}</td>
                <td className="align-right"><MinimumStockEditor variantId={variant.id} value={variant.minimum_stock} canEdit={canManage} /></td>
              </tr>;
            })}</tbody></table></div>
        )}
      </section>
    </>
  );
}

export function OrdersPage() {
  const query = useQuery({ queryKey: ["orders"], queryFn: fetchOrders });
  const [search, setSearch] = useState("");
  const all = query.data ?? [];
  const orders = all.filter((order) => matches(`${order.name} ${order.shopify_order_id} ${order.customer_email} ${order.status} ${order.financial_status} ${order.fulfillment_status}`, search));
  const total = all.filter((order) => order.status !== "cancelled").reduce((sum, order) => sum + (Number(order.total) || 0), 0);
  const pending = all.filter((order) => order.status === "pending" || order.status === "confirmed").length;
  return (
    <>
      <PageHeading eyebrow="SALES ACTIVITY" title="Orders" description="Your orders as synced from Shopify. Orders are created and changed in Shopify.">
        <button className="button button-secondary" onClick={() => void query.refetch()}><RefreshCw size={16} /> Refresh</button>
      </PageHeading>
      <section className="orders-overview">
        <StatCard label="Total orders" value={query.isLoading ? "—" : all.length} note="Synced from Shopify" />
        <StatCard label="Awaiting fulfillment" value={query.isLoading ? "—" : pending} note="Pending or confirmed" />
        <StatCard label="Order value" value={query.isLoading ? "—" : formatCurrency(total)} note="Excluding cancelled orders" />
      </section>
      <section className="panel list-panel">
        <div className="list-toolbar"><div><h2>All orders <span className="count-badge">{all.length}</span></h2><p>Latest first</p></div><label className="table-search"><Search size={15} /><input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search orders..." /></label></div>
        {query.isLoading ? <LoadingState /> : query.isError ? <ErrorState onRetry={() => void query.refetch()} /> : orders.length === 0 ? <EmptyState message={search ? "No orders match your search." : "Your orders will appear here once they sync."} /> : <OrdersTable orders={orders} />}
      </section>
    </>
  );
}
