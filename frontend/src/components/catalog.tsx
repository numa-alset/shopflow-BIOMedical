import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Check, Pencil, X } from "lucide-react";
import { manage } from "../api/endpoints";
import type { Order, ProductVariant } from "../api/types";
import { apiErrorMessage } from "../lib/errors";
import { formatCurrency, formatDate, humanize, orderNumber } from "../lib/format";
import { useToast } from "./toast";
import { EmptyState, StatusPill } from "./ui";

export function ProductGlyph({ name, index = 0 }: { name: string; index?: number }) {
  const palette = ["mint", "lavender", "peach", "blue", "yellow"];
  return <span className={`product-glyph ${palette[index % palette.length]}`}>{name.trim().slice(0, 1).toUpperCase() || "P"}</span>;
}

export function stockTone(status: ProductVariant["stock_status"]) {
  if (status === "out_of_stock" || status === "oversold") return "out";
  if (status === "low_stock") return "low";
  if (status === "not_configured" || status === "not_tracked") return "unset";
  return "healthy";
}

const STOCK_LABELS: Partial<Record<ProductVariant["stock_status"], string>> = {
  not_configured: "no minimum",
  not_tracked: "not tracked",
  out_of_stock: "out of stock",
  low_stock: "low stock",
  oversold: "oversold",
};

export function stockLabel(status: ProductVariant["stock_status"]) {
  return STOCK_LABELS[status] ?? status.replace(/_/g, " ");
}

/** Shopify's quantity is meaningless for untracked items; negative means oversold. */
export function needsAttention(status: ProductVariant["stock_status"]) {
  return status === "low_stock" || status === "out_of_stock" || status === "oversold";
}

export function OrdersTable({ orders }: { orders: Order[] }) {
  if (!orders.length) return <EmptyState message="Orders will show here when your store receives them." />;
  return (
    <div className="table-scroll">
      <table>
        <thead><tr><th>ORDER</th><th>CUSTOMER</th><th>DATE</th><th>STATUS</th><th className="align-right">TOTAL</th></tr></thead>
        <tbody>{orders.map((order) => <tr key={order.id}>
          <td><span className="order-number">{order.name || `#${orderNumber(order.shopify_order_id)}`}</span><small className="cell-subtitle">{order.items.length} {order.items.length === 1 ? "item" : "items"}</small></td>
          <td><span className="customer-email">{order.customer_email || "Guest customer"}</span></td>
          <td className="date-cell">{formatDate(order.shopify_created_at)}</td>
          <td><StatusPill status={order.status} />{order.financial_status && <small className="cell-subtitle">{humanize(order.financial_status)} · {humanize(order.fulfillment_status).toLowerCase()}</small>}</td>
          <td className="align-right amount-cell">{formatCurrency(order.total, order.currency)}</td>
        </tr>)}</tbody>
      </table>
    </div>
  );
}

/**
 * Minimum stock cell. Owners and admins edit it in place; saving opens or resolves
 * stock alerts on the backend (V2-09) and is audited.
 */
export function MinimumStockEditor({ variantId, value, canEdit, onSaved }: {
  variantId: number; value: number | null | undefined; canEdit: boolean; onSaved?: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const queryClient = useQueryClient();
  const toast = useToast();

  const save = useMutation({
    mutationFn: (minimum: number | null) => manage.setMinimumStock(variantId, minimum),
    onSuccess: (variant) => {
      setEditing(false);
      toast.success(variant.minimum_stock === null ? `Minimum cleared for ${variant.sku || variant.title}.` : `Minimum for ${variant.sku || variant.title} set to ${variant.minimum_stock}.`);
      void queryClient.invalidateQueries({ queryKey: ["variants"] });
      void queryClient.invalidateQueries({ queryKey: ["products"] });
      void queryClient.invalidateQueries({ queryKey: ["manage", "alerts"] });
      onSaved?.();
    },
    onError: (error) => toast.error(apiErrorMessage(error)),
  });

  if (!editing) {
    return (
      <span className="min-stock-cell">
        {value ?? <span className="muted-text">Not set</span>}
        {canEdit && <button className="icon-button icon-button-small" aria-label="Edit minimum stock" onClick={() => { setDraft(value?.toString() ?? ""); setEditing(true); }}><Pencil size={13} /></button>}
      </span>
    );
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const trimmed = draft.trim();
    if (trimmed === "") return save.mutate(null);
    const number = Number(trimmed);
    if (!Number.isInteger(number) || number < 0) return toast.error("Minimum stock must be a whole number, 0 or more.");
    save.mutate(number);
  }

  return (
    <form className="min-stock-form" onSubmit={submit}>
      <input aria-label="Minimum stock" type="number" min={0} step={1} value={draft} autoFocus placeholder="None"
        onChange={(event) => setDraft(event.target.value)} onKeyDown={(event) => { if (event.key === "Escape") setEditing(false); }} />
      <button className="icon-button icon-button-small confirm" type="submit" aria-label="Save minimum" disabled={save.isPending}>{save.isPending ? <span className="spinner spinner-small" /> : <Check size={14} />}</button>
      <button className="icon-button icon-button-small" type="button" aria-label="Cancel" onClick={() => setEditing(false)}><X size={14} /></button>
    </form>
  );
}
