import { useCallback, useEffect, useRef, useState } from "react";
import type { CharacterBundle } from "./characters.ts";
import { chatRequest } from "./chat.ts";
import { t } from "./i18n/store.ts";
import type { CharacterChangedPayload } from "./events.ts";

export const CHARACTER_CHANGED_EVENT = "pda:character-changed";
export const MAX_STALE_STREAM_IDS = 64;

export type ActiveCharacterMeta = {
  character_id: string;
  bundle_version: number;
  generation_id: string;
  epoch: number;
  version: number;
  updated_at?: string;
};

export type ActiveCharacterBundle = CharacterBundle & {
  active: ActiveCharacterMeta;
};

export type CharacterIdentity = {
  characterId: string;
  bundleVersion: number;
  generationId: string | null;
  epoch: number;
};

export type StaleStreamSource = {
  readonly states?: Readonly<Record<string, unknown>>;
  readonly partials?: Readonly<Record<string, unknown>>;
  readonly parts?: Readonly<Record<string, unknown>>;
};

export type CharacterChangedListener = (payload: CharacterChangedPayload) => void;

const localListeners = new Set<CharacterChangedListener>();

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function finiteNumber(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

function nonEmptyString(value: unknown): string | undefined {
  return typeof value === "string" && value.length > 0 ? value : undefined;
}

export function normalizeActiveCharacterBundle(value: unknown): ActiveCharacterBundle | null {
  if (!isRecord(value)) return null;
  let bundleRecord: Record<string, unknown> = value;
  if (isRecord(value.character) && typeof value.id !== "string") {
    bundleRecord = value.character;
  }
  const bundleId = nonEmptyString(bundleRecord.id);
  if (!bundleId) return null;
  const bundleVersion = finiteNumber(bundleRecord.version) ?? 1;
  const activeRecord = isRecord(value.active) ? value.active : null;
  const active: ActiveCharacterMeta = {
    character_id: nonEmptyString(activeRecord?.character_id) ?? bundleId,
    bundle_version: finiteNumber(activeRecord?.bundle_version) ?? bundleVersion,
    generation_id:
      nonEmptyString(activeRecord?.generation_id) ?? `${bundleId}:${bundleVersion}`,
    epoch: finiteNumber(activeRecord?.epoch) ?? 0,
    version: finiteNumber(activeRecord?.version) ?? bundleVersion,
    ...(typeof activeRecord?.updated_at === "string"
      ? { updated_at: activeRecord.updated_at }
      : {}),
  };
  return { ...(bundleRecord as unknown as CharacterBundle), active };
}

export async function readActiveCharacter(
  signal?: AbortSignal,
): Promise<ActiveCharacterBundle> {
  const raw = await chatRequest<unknown>("/characters/active", { signal });
  const bundle = normalizeActiveCharacterBundle(raw);
  if (!bundle) {
    throw new Error(t("character.active.invalidResponse"));
  }
  return bundle;
}

export function parseCharacterChangedPayload(
  value: unknown,
): CharacterChangedPayload | null {
  if (!isRecord(value)) return null;
  const characterId = nonEmptyString(value.character_id);
  const bundleVersion = finiteNumber(value.bundle_version);
  const personaId = typeof value.persona_id === "string" ? value.persona_id : undefined;
  const generationId = nonEmptyString(value.generation_id);
  const epoch = finiteNumber(value.epoch);
  const activeVersion = finiteNumber(value.active_version);
  const conversationId =
    typeof value.conversation_id === "string" ? value.conversation_id : undefined;
  const eventSeq = finiteNumber(value.event_seq);
  if (
    !characterId ||
    bundleVersion === undefined ||
    personaId === undefined ||
    !generationId ||
    epoch === undefined ||
    activeVersion === undefined ||
    conversationId === undefined ||
    eventSeq === undefined
  ) {
    return null;
  }

  let previous: CharacterChangedPayload["previous"] = null;
  if (value.previous !== null && value.previous !== undefined) {
    if (!isRecord(value.previous)) return null;
    const prevCharacterId = nonEmptyString(value.previous.character_id);
    const prevBundleVersion = finiteNumber(value.previous.bundle_version);
    const prevGenerationId = nonEmptyString(value.previous.generation_id);
    const prevEpoch = finiteNumber(value.previous.epoch);
    if (
      !prevCharacterId ||
      prevBundleVersion === undefined ||
      !prevGenerationId ||
      prevEpoch === undefined
    ) {
      return null;
    }
    previous = {
      character_id: prevCharacterId,
      bundle_version: prevBundleVersion,
      generation_id: prevGenerationId,
      epoch: prevEpoch,
    };
  }

  return {
    character_id: characterId,
    bundle_version: bundleVersion,
    persona_id: personaId,
    generation_id: generationId,
    epoch,
    active_version: activeVersion,
    conversation_id: conversationId,
    event_seq: eventSeq,
    previous,
  };
}

export function characterIdentityFromBundle(
  bundle: ActiveCharacterBundle | CharacterBundle | null | undefined,
): CharacterIdentity | null {
  if (!bundle) return null;
  const active = isRecord((bundle as Partial<ActiveCharacterBundle>).active)
    ? (bundle as ActiveCharacterBundle).active
    : null;
  return {
    characterId: nonEmptyString(active?.character_id) ?? bundle.id,
    bundleVersion: finiteNumber(active?.bundle_version) ?? bundle.version,
    generationId:
      nonEmptyString(active?.generation_id) ?? `${bundle.id}:${bundle.version}`,
    epoch: finiteNumber(active?.epoch) ?? 0,
  };
}

export function characterIdentityFromPayload(
  payload: CharacterChangedPayload,
): CharacterIdentity {
  return {
    characterId: payload.character_id,
    bundleVersion: payload.bundle_version,
    generationId: payload.generation_id,
    epoch: payload.epoch,
  };
}

export function characterGenerationChanged(
  previous: CharacterIdentity | null | undefined,
  next: CharacterIdentity | null | undefined,
): boolean {
  if (!previous || !next) return false;
  if (previous.generationId !== null && next.generationId !== null) {
    return (
      previous.generationId !== next.generationId || previous.epoch !== next.epoch
    );
  }
  return (
    previous.characterId !== next.characterId ||
    previous.bundleVersion !== next.bundleVersion ||
    previous.generationId !== next.generationId ||
    previous.epoch !== next.epoch
  );
}

export function lastCharacterChangedIndex(
  events: readonly { readonly type?: unknown }[],
): number {
  for (let index = events.length - 1; index >= 0; index -= 1) {
    if (events[index]?.type === "character.changed") return index;
  }
  return -1;
}

export function collectStaleStreamIds(
  source: StaleStreamSource | null | undefined,
  extras: readonly (string | null | undefined)[] = [],
): string[] {
  const ids: string[] = [];
  const seen = new Set<string>();
  const add = (value: unknown) => {
    if (typeof value !== "string" || value.length === 0 || seen.has(value)) return;
    seen.add(value);
    ids.push(value);
  };
  for (const key of Object.keys(source?.states ?? {})) add(key);
  for (const key of Object.keys(source?.partials ?? {})) add(key);
  for (const key of Object.keys(source?.parts ?? {})) add(key);
  for (const value of extras) add(value);
  return ids.length > MAX_STALE_STREAM_IDS ? ids.slice(-MAX_STALE_STREAM_IDS) : ids;
}

export function characterChangedPayloadFromBundle(
  bundle: ActiveCharacterBundle,
  previous: CharacterIdentity | null = null,
  eventSeq = 0,
  conversationId = "",
): CharacterChangedPayload {
  return {
    character_id: bundle.id,
    bundle_version: bundle.active.bundle_version,
    persona_id: bundle.persona_id,
    generation_id: bundle.active.generation_id,
    epoch: bundle.active.epoch,
    active_version: bundle.active.version,
    conversation_id: conversationId,
    event_seq: Number.isFinite(eventSeq) ? eventSeq : 0,
    previous: previous
      ? {
          character_id: previous.characterId,
          bundle_version: previous.bundleVersion,
          generation_id: previous.generationId ?? "",
          epoch: previous.epoch,
        }
      : null,
  };
}

export function notifyCharacterChanged(payload: CharacterChangedPayload): void {
  if (
    typeof window !== "undefined" &&
    typeof window.dispatchEvent === "function" &&
    typeof CustomEvent === "function"
  ) {
    window.dispatchEvent(
      new CustomEvent(CHARACTER_CHANGED_EVENT, { detail: payload }),
    );
    return;
  }
  for (const listener of localListeners) {
    try {
      listener(payload);
    } catch {
      // A broken listener must not stop delivery to other subscribers.
    }
  }
}

export function subscribeCharacterChanged(
  listener: CharacterChangedListener,
): () => void {
  if (
    typeof window !== "undefined" &&
    typeof window.addEventListener === "function" &&
    typeof CustomEvent === "function"
  ) {
    const handler = (event: Event) => {
      const parsed = parseCharacterChangedPayload((event as CustomEvent).detail);
      if (!parsed) return;
      try {
        listener(parsed);
      } catch {
        // A broken listener must not stop delivery to other subscribers.
      }
    };
    window.addEventListener(CHARACTER_CHANGED_EVENT, handler);
    return () => window.removeEventListener(CHARACTER_CHANGED_EVENT, handler);
  }
  localListeners.add(listener);
  return () => {
    localListeners.delete(listener);
  };
}

export type ActiveCharacterState = {
  readonly bundle: ActiveCharacterBundle | null;
  readonly error: unknown | null;
  readonly loading: boolean;
  readonly refresh: () => Promise<ActiveCharacterBundle | null>;
};

/**
 * Durable active character for server-synced UIs. Refreshes on mount, local
 * character switch notifications, focus, online, and visible tab changes while
 * coalescing overlapping fetches and retaining the last bundle on errors.
 */
export function useActiveCharacter(enabled = true): ActiveCharacterState {
  const [bundle, setBundle] = useState<ActiveCharacterBundle | null>(null);
  const [error, setError] = useState<unknown | null>(null);
  const [loading, setLoading] = useState<boolean>(enabled);
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const mountedRef = useRef(true);
  const inFlightRef = useRef<Promise<ActiveCharacterBundle | null> | null>(null);
  const queuedRef = useRef(false);
  const abortRef = useRef<AbortController | null>(null);

  const refresh = useCallback(async (): Promise<ActiveCharacterBundle | null> => {
    if (!enabledRef.current) return null;
    if (inFlightRef.current) {
      queuedRef.current = true;
      return inFlightRef.current;
    }

    const runOnce = async (): Promise<ActiveCharacterBundle | null> => {
      const controller = new AbortController();
      abortRef.current = controller;
      if (mountedRef.current) setLoading(true);
      try {
        const next = await readActiveCharacter(controller.signal);
        if (mountedRef.current && !controller.signal.aborted) {
          setBundle(next);
          setError(null);
        }
        return next;
      } catch (reason) {
        if (mountedRef.current && !controller.signal.aborted) {
          setError(reason);
        }
        return null;
      } finally {
        if (abortRef.current === controller) abortRef.current = null;
        if (mountedRef.current) setLoading(false);
      }
    };

    const outer = (async () => {
      let result = await runOnce();
      while (queuedRef.current && enabledRef.current) {
        queuedRef.current = false;
        result = await runOnce();
      }
      queuedRef.current = false;
      inFlightRef.current = null;
      return result;
    })();
    inFlightRef.current = outer;
    return outer;
  }, []);

  useEffect(() => {
    if (!enabled) {
      mountedRef.current = false;
      setLoading(false);
      return;
    }
    mountedRef.current = true;
    const requestRefresh = () => {
      void refresh();
    };
    const onFocus = () => requestRefresh();
    const onOnline = () => requestRefresh();
    const onVisibility = () => {
      if (typeof document === "undefined" || !document.hidden) requestRefresh();
    };
    const unsubscribe = subscribeCharacterChanged(() => requestRefresh());
    if (typeof window !== "undefined") {
      window.addEventListener("focus", onFocus);
      window.addEventListener("online", onOnline);
    }
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibility);
    }
    requestRefresh();
    return () => {
      mountedRef.current = false;
      unsubscribe();
      if (typeof window !== "undefined") {
        window.removeEventListener("focus", onFocus);
        window.removeEventListener("online", onOnline);
      }
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibility);
      }
      abortRef.current?.abort();
      abortRef.current = null;
      inFlightRef.current = null;
      queuedRef.current = false;
    };
  }, [enabled, refresh]);

  return { bundle, error, loading, refresh };
}
