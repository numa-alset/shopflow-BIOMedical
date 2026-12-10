import { useCallback, useMemo } from "react";
import { useSearchParams } from "react-router-dom";

/**
 * Filter state kept in the URL, so a filtered view can be reloaded and shared.
 * Changing any filter other than `page` goes back to page 1.
 */
export function useUrlFilters<K extends string>(defaults: Record<K, string>) {
  const [params, setParams] = useSearchParams();

  const values = useMemo(() => {
    const result = { ...defaults };
    (Object.keys(defaults) as K[]).forEach((key) => {
      const value = params.get(key);
      if (value !== null) result[key] = value;
    });
    return result;
  }, [params]);

  const set = useCallback((changes: Partial<Record<K | "page", string>>) => {
    setParams((current) => {
      const next = new URLSearchParams(current);
      Object.entries(changes).forEach(([key, value]) => {
        const fallback = (defaults as Record<string, string>)[key] ?? "";
        if (value === undefined || value === "" || value === fallback) next.delete(key);
        else next.set(key, value as string);
      });
      if (!("page" in changes)) next.delete("page");
      return next;
    }, { replace: true });
  }, [setParams]);

  const page = Number(params.get("page") ?? "1") || 1;
  return { values, set, page, setPage: (value: number) => set({ page: value === 1 ? "" : String(value) } as Partial<Record<K | "page", string>>) };
}
