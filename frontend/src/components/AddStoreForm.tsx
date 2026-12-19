import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { createShop } from "../api/endpoints";
import type { ShopCreated } from "../api/types";
import { apiErrorMessage } from "../lib/errors";

/**
 * Add a store of our Shopify organization (V2-37). The ShopFlow app must already be
 * installed on it: the backend tests the connection, subscribes the webhooks and queues
 * the first catalog sync. A failed connection keeps the store with the reason.
 */
export function AddStoreForm({ onAdded }: { onAdded: (result: ShopCreated) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [domain, setDomain] = useState("");
  const add = useMutation({
    mutationFn: createShop,
    onSuccess: (result) => {
      setName("");
      setDomain("");
      void queryClient.invalidateQueries({ queryKey: ["shops"] });
      onAdded(result);
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    add.mutate({ name, domain });
  }

  return (
    <form className="add-store-form" onSubmit={submit}>
      <label>Store name<input value={name} onChange={(event) => setName(event.target.value)} placeholder="Nordlicht Supply EU" maxLength={255} /></label>
      <label>Shopify domain<input value={domain} onChange={(event) => setDomain(event.target.value)} placeholder="nordlicht-eu.myshopify.com" required /></label>
      {add.isError && <p className="auth-error" role="alert">{apiErrorMessage(add.error, "The store could not be added.")}</p>}
      <button className="button button-primary" type="submit" disabled={add.isPending || !domain.trim()}>
        {add.isPending ? <span className="button-spinner" /> : <Plus size={16} />}{add.isPending ? "Adding and testing..." : "Add store"}
      </button>
      <small className="muted-text">Install the ShopFlow app on the store first (same Shopify organization). You become its owner.</small>
    </form>
  );
}
