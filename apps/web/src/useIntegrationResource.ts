import { useCallback, useEffect, useState } from "react";
import { failureMessage } from "./integrations";
import { integrationApiFetch } from "./integrationsApi";

export type IntegrationResourceEndpoint =
  | "tools"
  | "widgets"
  | "prompts"
  | "resources";

export type IntegrationResource<T> = {
  open: boolean;
  loading: boolean;
  error: string;
  items: T[] | null;
  toggle: () => void;
  reload: () => Promise<void>;
};

export type IntegrationResourceResponse<T> = {
  open: boolean;
  loading: boolean;
  error: string;
  data: T | null;
  toggle: () => void;
  reload: () => Promise<void>;
};

export function useIntegrationResourceResponse<T>(
  integrationId: string,
  endpoint: IntegrationResourceEndpoint,
  errorFallback: string,
  autoLoadKey?: string,
): IntegrationResourceResponse<T> {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [data, setData] = useState<T | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const response = await integrationApiFetch<T>(`/${integrationId}/${endpoint}`);
      setData(response);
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

  return { open, loading, error, data, toggle, reload };
}

export function useIntegrationResource<T>(
  integrationId: string,
  endpoint: "tools" | "widgets" | "prompts",
  errorFallback: string,
  autoLoadKey?: string,
): IntegrationResource<T> {
  const response = useIntegrationResourceResponse<{ items: T[] }>(
    integrationId,
    endpoint,
    errorFallback,
    autoLoadKey,
  );
  return {
    ...response,
    items: response.data?.items ?? null,
  };
}
