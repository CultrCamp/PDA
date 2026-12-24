import { useCallback, useEffect, useState } from "react";
import { failureMessage } from "./integrations";
import { integrationApiFetch } from "./integrationsApi";

export type IntegrationResource<T> = {
  open: boolean;
  loading: boolean;
  error: string;
  items: T[] | null;
  toggle: () => void;
  reload: () => Promise<void>;
};

export function useIntegrationResource<T>(
  integrationId: string,
  endpoint: "tools" | "widgets",
  errorFallback: string,
  autoLoadKey?: string,
): IntegrationResource<T> {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [items, setItems] = useState<T[] | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await integrationApiFetch<{ items: T[] }>(`/${integrationId}/${endpoint}`);
      setItems(data.items);
    } catch (failure) {
      setError(failureMessage(failure, errorFallback));
    } finally {
      setLoading(false);
    }
  }, [integrationId, endpoint, errorFallback]);

  useEffect(() => {
    if (autoLoadKey === undefined) return;
    void reload();
  }, [autoLoadKey, reload]);

  function toggle() {
    if (open) {
      setOpen(false);
      return;
    }
    setOpen(true);
    void reload();
  }

  return { open, loading, error, items, toggle, reload };
}
