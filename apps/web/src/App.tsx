import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { AvatarMotionState } from "@pda/live2d-adapter";
import { authenticatedFetch } from "./authApi.ts";
import { AvatarStage } from "./AvatarStage";
import {
  chatRequest,
  ChatRequestError,
  deleteAttachment,
  readAttachmentLimits,
  readDiagnostics,
  readEphemeralStatus,
  readEventsPage,
  readMessages,
  readRetention,
  setEphemeralRecall,
  startEphemeral,
  stopEphemeral,
  uploadAttachment,
} from "./chat";
import type {
  Attachment,
  AttachmentLimits,
  Conversation,
  EphemeralStatus,
  Message,
  TurnState,
  WidgetPart,
} from "./chat";
import { canAttachMore, validateAttachmentFile } from "./attachments.ts";
import { ChatComposer } from "./ChatComposer";
import { ChatMessages } from "./ChatMessages";
import { ChatSheetHandle } from "./ChatSheetHandle";
import { EmergencyBanner } from "./EmergencyBanner";
import { readEmergencyBanner } from "./emergency";
import type { EmergencyBannerState } from "./emergency";
import { previousAssistantReply, turnOutcome } from "./chatTurn.ts";
import { WidgetScreen } from "./MessageContent";
import {
  activeCompletedTurnSnapshot,
  hasSucceededAssistantReply,
  resolveWidgetRail,
} from "./widgets";
import type { CompletedTurnSnapshot } from "./widgets";
import {
  describeDegradedDiagnostics,
  detectBlockedSlot,
} from "./slotDiagnostics";
import type { BlockedSlotNotice } from "./slotDiagnostics";
import { HistoryView } from "./HistoryView";
import type { AsyncUiState } from "./HistoryView";
import { InboxView } from "./InboxView.tsx";
import { MemoryView } from "./MemoryView";
import { KnowledgeView, useKnowledgeCharacter } from "./KnowledgeView";
import { AgenticTasksView } from "./AgenticTasksView";
import { AvailabilityList } from "./AvailabilityList";
import {
  availabilityRows,
  hasExternalLimit,
  offlineAvailabilityRows,
  readAvailability,
} from "./availability";
import type { Availability } from "./availability";
import { InfraView } from "./InfraView";
import { emotionMatchesPersona, idleMotionFromPlan, mergeEmotionSnapshot } from "./emotion.ts";
import { readEmotionState } from "./emotionApi.ts";
import type { EmotionSnapshot } from "./emotion.ts";
import { useExpressionIntensity } from "./useExpressionIntensity";
import { useAvatarPreferences } from "./useAvatarPreferences";
import { detectCaptureCapabilities } from "./capture/capabilities";
import type { CaptureCapabilities, CaptureKind } from "./capture/capabilities";
import {
  readVisionCapabilities,
  VISION_FAILURE_MESSAGE,
  VISION_UNAVAILABLE_MESSAGE,
} from "./capture/api";
import { useCaptureController } from "./capture/useCaptureController";
import type { CaptureStatus } from "./capture/controller";
import type { GazePoint } from "./capture/faceTracker";
import {
  navigateTo,
  navForRoute,
  notifyAuthDenied,
  parseAppRoute,
  usePathname,
} from "./navigation";
import { expireSession, isSessionExpiredStatus } from "./sessionExpiry";
import {
  isSpeechEnabledMode,
  isVoiceMode,
  readChatMode,
  readSidebarCollapsed,
  toServerChatMode,
  writeChatMode,
  writeSidebarCollapsed,
} from "./devicePrefs";
import type { ChatMode } from "./devicePrefs";
import { PwaStatusPanel } from "./PwaStatusPanel";
import { usePwaPanel } from "./usePwaPanel";
import {
  applyTurnLifecycle,
  chatEventFinalizesSpeech,
  completedTurnSnapshot,
  connectRealtimeStream,
  eventsCatchUpFailureNeedsFullSync,
  eventsCatchUpNeedsFullSync,
  mergeMessages,
  messageCatchUpCursor,
  MessageCatchUpCoordinator,
  RealtimeEventTracker,
  shouldRetryAfterOnline,
  shouldScheduleReconnectAfterLoadFailure,
  streamErrorFinalizesSpeech,
  turnStateForLifecycleEvent,
} from "./realtime";
import type {
  RealtimeEvent,
  RealtimeTransport,
  SpeechEvent,
  TransportPreference,
} from "./realtime";
import { VoicePlayer } from "./voicePlayer";
import { SpeechPerformance } from "./speechPerformance";
import { publishSpeechCue } from "./speechSync";
import type { CharacterChangedPayload, ConversationChangedPayload } from "./events.ts";
import {
  characterChangedPayloadFromBundle,
  characterGenerationChanged,
  characterIdentityFromBundle,
  characterIdentityFromPayload,
  collectStaleStreamIds,
  lastCharacterChangedIndex,
  MAX_STALE_STREAM_IDS,
  notifyCharacterChanged,
  parseCharacterChangedPayload,
  readActiveCharacter,
  subscribeCharacterChanged,
} from "./activeCharacter.ts";
import type {
  ActiveCharacterBundle,
  CharacterIdentity,
} from "./activeCharacter.ts";
import { ChatTopBar, PdaShell, ReadySoonView } from "./ui/shell";
import { Badge, Button } from "./ui/primitives";
import { ChevronRightIcon } from "./ui/icons";

type ReplyStateTag = "idle" | "partial" | "final" | "cancelled" | "failed" | "disconnected";

function detectBrowserCaptureCapabilities(): CaptureCapabilities {
  if (typeof window === "undefined" || typeof navigator === "undefined") {
    return {
      camera: { supported: false, reason: "user_media_unavailable" },
      screen: { supported: false, reason: "display_media_unavailable" },
      faceDetector: "fallback",
    };
  }
  const mediaDevices = navigator.mediaDevices;
  const nav = navigator as Navigator & { userAgentData?: { mobile?: boolean } };
  const coarsePointer =
    typeof window.matchMedia === "function"
      ? window.matchMedia("(pointer: coarse)").matches
      : undefined;
  return detectCaptureCapabilities({
    isSecureContext: window.isSecureContext,
    mediaDevices: mediaDevices
      ? {
          getUserMedia: mediaDevices.getUserMedia,
          getDisplayMedia: mediaDevices.getDisplayMedia,
        }
      : null,
    userAgentDataMobile: nav.userAgentData?.mobile,
    userAgent: navigator.userAgent,
    coarsePointer,
    viewportWidth: window.innerWidth,
    FaceDetector: (window as unknown as { FaceDetector?: unknown }).FaceDetector,
  });
}

export function App() {
  const pathname = usePathname();
  const route = parseAppRoute(pathname);
  const routeNav = navForRoute(route, pathname);
  const knowledgeCharacter = useKnowledgeCharacter(route.kind === "knowledge");

  const [conversation, setConversation] = useState<Conversation>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [partials, setPartials] = useState<Record<string, string>>({});
  const [partialWidgets, setPartialWidgets] = useState<Record<string, WidgetPart[]>>({});
  const [connection, setConnection] = useState("연결 중");
  const [reconnecting, setReconnecting] = useState(false);
  const [activeTransport, setActiveTransport] = useState<RealtimeTransport | null>(null);
  const [transportPreference, setTransportPreference] = useState<TransportPreference>("auto");
  const [lastEventSeq, setLastEventSeq] = useState(0);
  const [notice, setNotice] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [draft, setDraft] = useState("");
  const [voiceCancel, setVoiceCancel] = useState(0);
  const [voiceStatus, setVoiceStatus] = useState("중지됨");
  const [speechOutput, setSpeechOutput] = useState(true);
  const [chatMode, setChatMode] = useState<ChatMode>(readChatMode);
  const [inboxSyncRevision, setInboxSyncRevision] = useState(0);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(readSidebarCollapsed);
  const [drawerCollapsed, setDrawerCollapsed] = useState(false);
  const [retentionDays, setRetentionDays] = useState(30);
  const [sending, setSending] = useState(false);
  const [awaitingTurnId, setAwaitingTurnId] = useState<string | null>(null);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [attachmentLimits, setAttachmentLimits] = useState<AttachmentLimits | null>(null);
  const [attaching, setAttaching] = useState(false);
  const [cancelling, setCancelling] = useState<string[]>([]);
  const [loadError, setLoadError] = useState(false);
  const [authDenied, setAuthDenied] = useState(false);
  const [backendMode, setBackendMode] = useState<"normal" | "degraded" | "unknown">("unknown");
  const [emergencyBanner, setEmergencyBanner] = useState<EmergencyBannerState>(null);
  const [availability, setAvailability] = useState<Availability | null>(null);
  const [slotBlocked, setSlotBlocked] = useState<BlockedSlotNotice | null>(null);
  const [emotion, setEmotion] = useState<EmotionSnapshot | null>(null);
  const [activeCharacterBundle, setActiveCharacterBundle] =
    useState<ActiveCharacterBundle | null>(null);
  const [voiceAvailable, setVoiceAvailable] = useState(true);
  const [ephemeral, setEphemeral] = useState<EphemeralStatus | null>(null);
  const [ephemeralBusy, setEphemeralBusy] = useState(false);
  const [widgetRailHidden, setWidgetRailHidden] = useState(false);
  const [completedTurn, setCompletedTurn] = useState<CompletedTurnSnapshot | null>(null);
  const [synced, setSynced] = useState(false);
  const { intensity: expressionIntensity } = useExpressionIntensity();
  const { reducedMotion } = useAvatarPreferences();
  const [captureCapabilities] = useState<CaptureCapabilities>(detectBrowserCaptureCapabilities);
  const [visionAvailable, setVisionAvailable] = useState<boolean | null>(null);
  const [captureGaze, setCaptureGaze] = useState<GazePoint | null>(null);
  const [lastStoppedCaptureKind, setLastStoppedCaptureKind] = useState<CaptureKind | null>(null);
  const captureVideoRef = useRef<HTMLVideoElement>(null);
  const chatWorkspaceRef = useRef<HTMLDivElement>(null);
  const chatPaneRef = useRef<HTMLDivElement>(null);
  const capture = useCaptureController({
    videoRef: captureVideoRef,
    conversationId: conversation?.id ?? null,
    chatMode,
    reducedMotion,
    onGazeChange: setCaptureGaze,
  });
  const previousCaptureStatusRef = useRef<CaptureStatus>("idle");
  const lastActiveCaptureKindRef = useRef<CaptureKind | null>(null);

  const {
    online,
    pwaPanelOpen,
    setPwaPanelOpen,
    installing,
    installFeedback,
    swRegistered,
    swUpdateAvailable,
    swRegistrationRef,
    installInfo,
    handleInstallPwa,
    handleApplySwUpdate,
  } = usePwaPanel({
    onOnline: () => {
      if (!shouldRetryAfterOnline(navigator.onLine, loadError, activeTransport !== null)) {
        return;
      }
      retryDelay.current = 1000;
      setNotice("");
      setLoadError(false);
      setReconnecting(false);
      setConnection("연결 중");
      setSynced(false);
      setAttempt((previous) => previous + 1);
    },
    onOffline: () => {
      setActiveTransport(null);
      setReconnecting(false);
      setConnection("오프라인");
      setSynced(false);
    },
  });

  const trackerRef = useRef(new RealtimeEventTracker());
  const messagesRef = useRef<Message[]>([]);
  messagesRef.current = messages;
  const chatModeRef = useRef<ChatMode>(chatMode);
  chatModeRef.current = chatMode;
  const speechOutputRef = useRef(true);
  const textPlayerRef = useRef<VoicePlayer | null>(null);
  const textPerformanceRef = useRef<SpeechPerformance | null>(null);
  const cancelledTurnIdsRef = useRef<Set<string>>(new Set());
  const pending = useRef<{ text: string; key: string; attachmentIds: string[] } | null>(null);
  const attachmentEpochRef = useRef(0);
  const end = useRef<HTMLDivElement>(null);
  const scrollNearEnd = useRef(true);
  const retryDelay = useRef(1000);
  const diagnosticsIssueRef = useRef<string | null>(null);
  const catchUpRef = useRef<(fullSync: boolean) => void>(() => {});
  const conversationEpochRef = useRef(0);
  const expressionIntensityRef = useRef(expressionIntensity);
  expressionIntensityRef.current = expressionIntensity;
  const activeIdentityRef = useRef<string | null>(null);
  const activeCharacterRef = useRef<ActiveCharacterBundle | null>(null);
  const activeCharacterIdentityRef = useRef<CharacterIdentity | null>(null);
  const activePersonaIdRef = useRef<string | null>(null);
  const activeConversationIdRef = useRef<string | null>(null);
  const staleStreamIdsRef = useRef<Set<string>>(new Set());
  const pendingConversationResumeSeqRef = useRef<number | null>(null);
  const characterGenerationRef = useRef<{ id: string | null; epoch: number | null }>({
    id: null,
    epoch: null,
  });
  const visionRefreshIdRef = useRef(0);

  const refreshVisionCapabilities = useCallback(async (): Promise<boolean> => {
    const id = ++visionRefreshIdRef.current;
    const capabilities = await readVisionCapabilities(fetch);
    if (id === visionRefreshIdRef.current) {
      setVisionAvailable(capabilities.available);
    }
    return capabilities.available;
  }, []);

  useEffect(() => {
    setChatMode(readChatMode());
    setSidebarCollapsed(readSidebarCollapsed());
  }, []);

  function changeChatMode(mode: ChatMode) {
    setChatMode(mode);
    writeChatMode(mode);
    chatModeRef.current = mode;
    if (!isSpeechEnabledMode(mode)) {
      setVoiceCancel((value) => value + 1);
      const performance = textPerformanceRef.current;
      const hadPlayback = performance
        ? performance.suppress("sfw")
        : (textPlayerRef.current?.stop() ?? false);
      if (hadPlayback) setVoiceStatus("음성 재생 중지됨");
    } else if (speechOutputRef.current) {
      textPerformanceRef.current?.resume();
    }
    if (isVoiceMode(mode)) {
      attachmentEpochRef.current += 1;
      setAttachments([]);
      capture.stop("chat_mode_changed");
    }
  }

  function toggleSidebar() {
    setSidebarCollapsed((previous) => {
      const next = !previous;
      writeSidebarCollapsed(next);
      return next;
    });
  }

  // Detect TTS capability so expression degrades when voice output is unavailable.
  useEffect(() => {
    const controller = new AbortController();
    void authenticatedFetch("/api/v1/voice/capabilities", {
      cache: "no-store",
      signal: controller.signal,
    })
      .then((response) => {
        if (isSessionExpiredStatus(response.status)) expireSession();
        return response.ok ? response.json() : null;
      })
      .then((value: { tts?: { available?: boolean } } | null) => {
        if (controller.signal.aborted) return;
        if (typeof value?.tts?.available === "boolean") {
          setVoiceAvailable(value.tts.available);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  // External service availability is polled while online; failures keep the last view.
  useEffect(() => {
    if (!online) return;
    const controller = new AbortController();
    const refresh = () => {
      void readAvailability(controller.signal).then(
        (value) => {
          if (!controller.signal.aborted) setAvailability(value);
        },
        () => {
          // Availability is optional; polling must not interrupt existing flows.
        },
      );
    };
    refresh();
    const timer = setInterval(refresh, 15000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, [online]);

  // Emergency mode is polled from the readiness endpoint; transient failures keep the last banner.
  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      void readEmergencyBanner(controller.signal).then(
        (banner) => {
          if (!controller.signal.aborted) setEmergencyBanner(banner);
        },
        () => {
          // Keep the last known banner when the readiness check fails transiently.
        },
      );
    };
    refresh();
    const timer = setInterval(refresh, 5000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, []);

  // Vision capability is re-queried non-blockingly whenever the chat screen is entered.
  useEffect(() => {
    if (route.kind !== "companion") return;
    void refreshVisionCapabilities();
  }, [route.kind, refreshVisionCapabilities]);

  useEffect(() => {
    if (capture.kind) lastActiveCaptureKindRef.current = capture.kind;
    const previous = previousCaptureStatusRef.current;
    if ((previous === "active" || previous === "requesting") && capture.status === "idle") {
      setLastStoppedCaptureKind(lastActiveCaptureKindRef.current);
    } else if (capture.status === "requesting" || capture.status === "active") {
      setLastStoppedCaptureKind(null);
    }
    previousCaptureStatusRef.current = capture.status;
  }, [capture.status, capture.kind]);

  useEffect(() => {
    if (capture.status !== "active") setCaptureGaze(null);
  }, [capture.status]);

  useEffect(() => {
    if (capture.status !== "active") return;
    const video = captureVideoRef.current;
    if (video && video.paused) {
      void video.play().catch(() => {});
    }
  }, [capture.status]);

  useEffect(() => {
    if (route.kind !== "companion") capture.stop("conversation_changed");
  }, [route.kind, capture.stop]);

  useEffect(() => {
    if (authDenied) capture.stop("conversation_changed");
  }, [authDenied, capture.stop]);

  useEffect(() => {
    if (!online) capture.stop("offline");
  }, [online, capture.stop]);

  // Temporary conversation state is server-shared and non-persistent.
  useEffect(() => {
    const controller = new AbortController();
    void readEphemeralStatus(controller.signal).then(
      (status) => {
        if (!controller.signal.aborted) setEphemeral(status);
      },
      () => {
        // Temporary mode is optional in isolated fixtures.
      },
    );
    return () => controller.abort();
  }, [attempt]);

  // Attachment limits drive the file picker accept list and size checks.
  useEffect(() => {
    const controller = new AbortController();
    void readAttachmentLimits(controller.signal).then(
      (limits) => {
        if (!controller.signal.aborted) setAttachmentLimits(limits);
      },
      () => {
        // Limits are optional in isolated fixtures; the server still enforces them.
      },
    );
    return () => controller.abort();
  }, [attempt]);

  // Active conversation realtime stream (WS primary + optional text SSE) with cursor replay & REST catch-up.
  useEffect(() => {
    const controller = new AbortController();
    let streamHandle: { close: () => void } | undefined;
    let refreshTimer: ReturnType<typeof setTimeout>;
    let reconnectTimer: ReturnType<typeof setTimeout>;
    let diagnosticsTimer: ReturnType<typeof setTimeout> | undefined;
    const catchUp = new MessageCatchUpCoordinator();

    const handleUnauthorized = (message: string) => {
      streamHandle?.close();
      trackerRef.current.reset();
      activeIdentityRef.current = null;
      activeCharacterRef.current = null;
      activeCharacterIdentityRef.current = null;
      activePersonaIdRef.current = null;
      activeConversationIdRef.current = null;
      staleStreamIdsRef.current.clear();
      characterGenerationRef.current = { id: null, epoch: null };
      textPerformanceRef.current?.setCharacterGeneration(null, null);
      setActiveCharacterBundle(null);
      setLastEventSeq(0);
      setConversation(undefined);
      setMessages([]);
      setPartials({});
      setPartialWidgets({});
      setWidgetRailHidden(false);
      setCompletedTurn(null);
      setSynced(false);
      setEmotion(null);
      setActiveTransport(null);
      setLoadError(true);
      setAuthDenied(true);
      setReconnecting(false);
      setConnection("인증 필요");
      conversationEpochRef.current += 1;
      setAwaitingTurnId(null);
      diagnosticsIssueRef.current = null;
      setNotice(message);
      notifyAuthDenied();
    };

    const scheduleReconnect = () => {
      if (!navigator.onLine) {
        setReconnecting(false);
        setConnection("오프라인");
        setSynced(false);
        return;
      }
      clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(() => {
        setNotice("");
        setAttempt((previous) => previous + 1);
      }, retryDelay.current);
      retryDelay.current = Math.min(retryDelay.current * 2, 8000);
    };

    const refreshEmotion = () => {
      if (controller.signal.aborted) return;
      void readEmotionState(controller.signal)
        .then((snapshot) => {
          if (!controller.signal.aborted) setEmotion(snapshot);
        })
        .catch(() => {
          // Emotion state is optional in isolated fixtures; keep the last view.
        });
    };

    const refreshEphemeral = () => {
      if (controller.signal.aborted) return;
      void readEphemeralStatus(controller.signal)
        .then((status) => {
          if (!controller.signal.aborted) setEphemeral(status);
        })
        .catch(() => {
          // Temporary mode is optional in isolated fixtures.
        });
    };

    const refreshActiveCharacter = async (): Promise<ActiveCharacterBundle | null> => {
      if (controller.signal.aborted) return null;
      try {
        const bundle = await readActiveCharacter(controller.signal);
        if (controller.signal.aborted) return null;
        const nextIdentity = characterIdentityFromBundle(bundle);
        const currentIdentity = activeCharacterIdentityRef.current;
        if (
          currentIdentity &&
          nextIdentity &&
          nextIdentity.epoch < currentIdentity.epoch
        ) {
          return null;
        }
        activeCharacterRef.current = bundle;
        activeCharacterIdentityRef.current = nextIdentity;
        activePersonaIdRef.current = bundle.persona_id;
        setActiveCharacterBundle(bundle);
        return bundle;
      } catch (error: unknown) {
        if (controller.signal.aborted) return null;
        if (error instanceof ChatRequestError && error.status === 401) {
          handleUnauthorized(error.message);
        }
        return null;
      }
    };

    const rememberStaleStreamIds = (ids: readonly string[]) => {
      const stale = staleStreamIdsRef.current;
      for (const id of ids) stale.add(id);
      while (stale.size > MAX_STALE_STREAM_IDS) {
        const oldest = stale.values().next().value;
        if (oldest === undefined) break;
        stale.delete(oldest);
      }
    };

    const catchUpMessages = (fullSync: boolean): void => {
      clearTimeout(refreshTimer);
      catchUp.request(fullSync);
      refreshTimer = setTimeout(() => {
        const run = catchUp.begin();
        const lastMessageSeq = messageCatchUpCursor(messagesRef.current, run.fullSync);
        void readMessages(controller.signal, lastMessageSeq).then(
          (incoming) => {
            if (controller.signal.aborted) return;
            if (!catchUp.succeed(run.generation)) return;
            setMessages((previous) =>
              lastMessageSeq === 0 ? incoming : mergeMessages(previous, incoming),
            );
            setWidgetRailHidden(false);
            setSynced(true);
          },
          (error: unknown) => {
            if (controller.signal.aborted) return;
            const isCurrent = catchUp.fail(run.generation, run.fullSync);
            if (error instanceof ChatRequestError && error.status === 401) {
              handleUnauthorized(error.message);
              return;
            }
            if (!isCurrent) return;
            setNotice("대화 이력을 불러올 수 없습니다.");
          },
        );
      }, 80);
    };
    catchUpRef.current = catchUpMessages;

    const applyActiveConversation = (active: Conversation): boolean => {
      const identity = `${active.id}:${active.ephemeral ? "1" : "0"}`;
      const previousIdentity = activeIdentityRef.current;
      activeIdentityRef.current = identity;
      activeConversationIdRef.current = active.id;
      activePersonaIdRef.current =
        active.character?.persona_id ?? active.persona_id ?? activePersonaIdRef.current;
      setConversation(active);
      if (previousIdentity === null || previousIdentity === identity) return false;
      const resumeSeq = pendingConversationResumeSeqRef.current ?? 0;
      pendingConversationResumeSeqRef.current = null;
      trackerRef.current.resetConversation(resumeSeq);
      conversationEpochRef.current += 1;
      pending.current = null;
      setLastEventSeq(0);
      setMessages([]);
      setPartials({});
      setPartialWidgets({});
      setWidgetRailHidden(true);
      setCompletedTurn(null);
      setSynced(false);
      setAttachments([]);
      setAwaitingTurnId(null);
      setCancelling([]);
      catchUpMessages(true);
      return true;
    };

    const refreshActiveConversation = async () => {
      if (controller.signal.aborted) return;
      try {
        const active = await chatRequest<Conversation>("/conversations/active", {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        const replaced = applyActiveConversation(active);
        refreshDiagnostics();
        refreshEmotion();
        if (!replaced) catchUpMessages(false);
      } catch (error: unknown) {
        if (controller.signal.aborted) return;
        if (error instanceof ChatRequestError && error.status === 401) {
          handleUnauthorized(error.message);
        }
      }
    };

    const performCharacterSwitch = (
      payload: CharacterChangedPayload,
      knownBundle?: ActiveCharacterBundle | null,
    ) => {
      if (controller.signal.aborted) return;
      const stale = collectStaleStreamIds(
        trackerRef.current,
        messagesRef.current
          .filter((message) => message.state === "queued" || message.state === "running")
          .map((message) => message.turn_id),
      );
      rememberStaleStreamIds(stale);

      activePersonaIdRef.current = payload.persona_id;
      if (payload.conversation_id) activeConversationIdRef.current = payload.conversation_id;
      activeCharacterIdentityRef.current = characterIdentityFromPayload(payload);
      if (knownBundle) {
        activeCharacterRef.current = knownBundle;
        activeCharacterIdentityRef.current = characterIdentityFromBundle(knownBundle);
        activePersonaIdRef.current = knownBundle.persona_id;
        setActiveCharacterBundle(knownBundle);
      }
      notifyCharacterChanged(payload);

      const hadPlayback = textPerformanceRef.current?.abort("character_switched") ?? false;
      textPlayerRef.current?.stop();
      if (hadPlayback) setVoiceStatus("음성 재생 중지됨");
      setVoiceCancel((value) => value + 1);
      characterGenerationRef.current = { id: payload.generation_id, epoch: payload.epoch };
      textPerformanceRef.current?.setCharacterGeneration(
        payload.generation_id,
        payload.epoch,
      );

      pendingConversationResumeSeqRef.current = payload.event_seq ?? 0;
      trackerRef.current.resetConversation(payload.event_seq ?? 0);
      setLastEventSeq(trackerRef.current.lastSeq);
      setPartials({});
      setPartialWidgets({});
      setWidgetRailHidden(true);
      setCompletedTurn(null);
      setSynced(false);
      setEmotion(null);
      setAwaitingTurnId(null);
      setCancelling([]);
      pending.current = null;
      conversationEpochRef.current += 1;

      if (!knownBundle) void refreshActiveCharacter();
      void refreshActiveConversation();
      void catchUpEvents();
      refreshDiagnostics();
      refreshEmotion();
    };

    const matchesCurrentActiveConversation = (payload: ConversationChangedPayload): boolean => {
      const identity = activeIdentityRef.current;
      const conversationId = payload.conversation_id;
      if (!identity || !conversationId) return false;
      const separator = identity.lastIndexOf(":");
      const currentId = identity.slice(0, separator);
      const currentEphemeral = identity.slice(separator + 1) === "1";
      if (currentId !== conversationId) return false;
      if (typeof payload.ephemeral === "boolean" && payload.ephemeral !== currentEphemeral) {
        return false;
      }
      return payload.active !== false;
    };

    const applyRealtimeEvent = (event: RealtimeEvent) => {
      if (controller.signal.aborted) return;
      if (event.kind === "chat") {
        const chatEvent = event.event;
        if (staleStreamIdsRef.current.has(chatEvent.stream_id)) return;
        const completedSnapshot =
          chatEvent.type === "chat.completed"
            ? completedTurnSnapshot(
                chatEvent.stream_id,
                trackerRef.current.partials[chatEvent.stream_id] ?? "",
                trackerRef.current.parts[chatEvent.stream_id] ?? [],
              )
            : null;
        const result = trackerRef.current.apply(chatEvent);
        if (!result.applied) return;
        if (completedSnapshot) {
          setCompletedTurn(completedSnapshot);
        } else if (chatEvent.type === "chat.failed" || chatEvent.type === "chat.cancelled") {
          setCompletedTurn((previous) =>
            previous && previous.turnId === result.streamId ? null : previous,
          );
        }
        setLastEventSeq(trackerRef.current.lastSeq);
        setPartials(trackerRef.current.partials);
        setPartialWidgets(trackerRef.current.parts);
        if (result.terminal) {
          setCancelling((previous) => previous.filter((turn) => turn !== result.streamId));
          if (chatEventFinalizesSpeech(chatEvent.type)) {
            textPerformanceRef.current?.completeGeneration(result.streamId);
          }
        }
        const lifecycleState = turnStateForLifecycleEvent(chatEvent.type);
        if (lifecycleState) {
          const errorCode =
            chatEvent.type === "chat.failed" ? chatEvent.payload.code : undefined;
          setMessages((previous) =>
            applyTurnLifecycle(previous, result.streamId, lifecycleState, errorCode),
          );
        }
        if (chatEvent.type !== "chat.delta" && chatEvent.type !== "chat.voice") {
          catchUpMessages(false);
          refreshEmotion();
        }
        if (result.terminal) {
          refreshDiagnostics();
        }
        return;
      }
      if (event.kind === "speech") {
        handleSpeechEvent(event.event);
        return;
      }
      const ownerEvent = event.event;
      if (!trackerRef.current.applyOwner(ownerEvent)) return;
      if (ownerEvent.type === "emotion.updated") {
        if (!emotionMatchesPersona(activePersonaIdRef.current, ownerEvent.payload)) return;
        setEmotion((previous) =>
          mergeEmotionSnapshot(previous, ownerEvent.payload, expressionIntensityRef.current),
        );
      } else if (
        ownerEvent.type === "notification.created" ||
        ownerEvent.type === "notification.read" ||
        ownerEvent.type === "notification.ack"
      ) {
        setInboxSyncRevision((value) => value + 1);
      } else if (ownerEvent.type === "character.changed") {
        const payload = parseCharacterChangedPayload(ownerEvent.payload);
        if (!payload) return;
        const current = activeCharacterIdentityRef.current;
        if (current) {
          const next = characterIdentityFromPayload(payload);
          if (current.generationId === next.generationId && current.epoch === next.epoch) {
            return;
          }
          if (current.epoch > next.epoch) return;
        }
        performCharacterSwitch(payload);
      } else if (ownerEvent.type === "conversation.changed") {
        if (matchesCurrentActiveConversation(ownerEvent.payload)) return;
        trackerRef.current.resetConversation(ownerEvent.payload.event_seq ?? 0);
        setLastEventSeq(trackerRef.current.lastSeq);
        setPartials(trackerRef.current.partials);
        setPartialWidgets(trackerRef.current.parts);
        setWidgetRailHidden(true);
        setCompletedTurn(null);
        setSynced(false);
        void refreshActiveConversation();
      }
    };

    const catchUpEvents = async () => {
      try {
        const previousLastSeq = trackerRef.current.lastSeq;
        const missed = await readEventsPage(
          previousLastSeq,
          trackerRef.current.lastOwnerSeq,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        if (missed.chat.length === 0 && missed.owner.length === 0) return;
        const needsFullSync = eventsCatchUpNeedsFullSync(previousLastSeq, missed.chat);
        let sawLifecycle = false;
        for (const event of missed.chat) {
          if (staleStreamIdsRef.current.has(event.stream_id)) continue;
          const completedSnapshot =
            event.type === "chat.completed"
              ? completedTurnSnapshot(
                  event.stream_id,
                  trackerRef.current.partials[event.stream_id] ?? "",
                  trackerRef.current.parts[event.stream_id] ?? [],
                )
              : null;
          const result = trackerRef.current.apply(event);
          if (!result.applied) continue;
          if (completedSnapshot) {
            setCompletedTurn(completedSnapshot);
          } else if (event.type === "chat.failed" || event.type === "chat.cancelled") {
            setCompletedTurn((previous) =>
              previous && previous.turnId === result.streamId ? null : previous,
            );
          }
          const lifecycleState = turnStateForLifecycleEvent(event.type);
          if (lifecycleState) {
            const errorCode = event.type === "chat.failed" ? event.payload.code : undefined;
            setMessages((previous) =>
              applyTurnLifecycle(previous, result.streamId, lifecycleState, errorCode),
            );
          }
          if (result.terminal) {
            sawLifecycle = true;
            setCancelling((previous) => previous.filter((turn) => turn !== result.streamId));
            if (chatEventFinalizesSpeech(event.type)) {
              textPerformanceRef.current?.completeGeneration(result.streamId);
            }
          } else if (event.type !== "chat.delta" && event.type !== "chat.voice") {
            sawLifecycle = true;
          }
        }
        setLastEventSeq(trackerRef.current.lastSeq);
        setPartials(trackerRef.current.partials);
        setPartialWidgets(trackerRef.current.parts);
        if (needsFullSync) {
          catchUpMessages(true);
        } else if (sawLifecycle) {
          catchUpMessages(false);
        }
        if (sawLifecycle || needsFullSync) {
          refreshDiagnostics();
          refreshEmotion();
        }
        let lastConversationChanged = -1;
        for (let index = 0; index < missed.owner.length; index += 1) {
          if (missed.owner[index].type === "conversation.changed") {
            lastConversationChanged = index;
          }
        }
        const lastCharacterChanged = lastCharacterChangedIndex(missed.owner);
        for (let index = 0; index < missed.owner.length; index += 1) {
          const ownerEvent = missed.owner[index];
          if (
            ownerEvent.type === "conversation.changed" &&
            index !== lastConversationChanged
          ) {
            trackerRef.current.applyOwner(ownerEvent);
            continue;
          }
          if (
            ownerEvent.type === "character.changed" &&
            index !== lastCharacterChanged
          ) {
            trackerRef.current.applyOwner(ownerEvent);
            continue;
          }
          applyRealtimeEvent({ kind: "owner", event: ownerEvent });
        }
      } catch (error: unknown) {
        if (controller.signal.aborted) return;
        if (error instanceof ChatRequestError && error.status === 401) {
          handleUnauthorized(error.message);
          return;
        }
        if (eventsCatchUpFailureNeedsFullSync(error)) {
          catchUpMessages(true);
        }
      }
    };

    const refreshDiagnostics = () => {
      if (controller.signal.aborted) return;
      void readDiagnostics(controller.signal)
        .then((diag) => {
          if (controller.signal.aborted || !diag) return;
          setBackendMode(diag.mode);
          const blocked = detectBlockedSlot(diag);
          setSlotBlocked(blocked);
          const issue = describeDegradedDiagnostics(diag);
          const issueKey = issue?.key ?? null;
          if (issueKey !== diagnosticsIssueRef.current) {
            diagnosticsIssueRef.current = issueKey;
            if (issue) {
              console.warn(`[pda] server degraded: ${issue.message}`, {
                worker: diag.worker,
                redis_wakeup: diag.redis_wakeup,
                slots: diag.slots ?? [],
              });
            } else {
              console.info("[pda] server ready");
            }
          }
          clearTimeout(diagnosticsTimer);
          if (diag.mode === "degraded" || blocked) {
            diagnosticsTimer = setTimeout(refreshDiagnostics, 4000);
          }
        })
        .catch((error: unknown) => {
          if (controller.signal.aborted) return;
          if (error instanceof ChatRequestError && error.status === 503) {
            const unavailableKey = "diagnostics:unavailable";
            if (diagnosticsIssueRef.current !== unavailableKey) {
              diagnosticsIssueRef.current = unavailableKey;
              console.warn("[pda] server diagnostics unavailable (503)");
            }
          }
          // Diagnostics endpoint is optional in isolated fixtures.
        });
    };

    const checkCharacterGeneration = async () => {
      if (controller.signal.aborted) return;
      try {
        const latest = await readActiveCharacter(controller.signal);
        if (controller.signal.aborted) return;
        const nextIdentity = characterIdentityFromBundle(latest);
        const previousIdentity = activeCharacterIdentityRef.current;
        if (
          previousIdentity &&
          nextIdentity &&
          nextIdentity.epoch < previousIdentity.epoch
        ) {
          return;
        }
        if (
          previousIdentity &&
          nextIdentity &&
          characterGenerationChanged(previousIdentity, nextIdentity)
        ) {
          const payload = characterChangedPayloadFromBundle(
            latest,
            previousIdentity,
            0,
            activeConversationIdRef.current ?? "",
          );
          performCharacterSwitch(payload, latest);
          return;
        }
        activeCharacterRef.current = latest;
        activeCharacterIdentityRef.current = nextIdentity;
        activePersonaIdRef.current = latest.persona_id;
        setActiveCharacterBundle(latest);
      } catch (error: unknown) {
        if (controller.signal.aborted) return;
        if (error instanceof ChatRequestError && error.status === 401) {
          handleUnauthorized(error.message);
        }
      }
    };

    const unsubscribeCharacterChanged = subscribeCharacterChanged((payload) => {
      if (controller.signal.aborted) return;
      const current = activeCharacterIdentityRef.current;
      if (current) {
        const next = characterIdentityFromPayload(payload);
        if (current.generationId === next.generationId && current.epoch === next.epoch) {
          return;
        }
        if (current.epoch > next.epoch) return;
      }
      performCharacterSwitch(payload);
    });
    const onCharacterVisibilityChange = () => {
      if (typeof document !== "undefined" && document.hidden) return;
      void checkCharacterGeneration();
    };
    const onCharacterOnline = () => {
      void checkCharacterGeneration();
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onCharacterVisibilityChange);
    }
    window.addEventListener("online", onCharacterOnline);

    void checkCharacterGeneration();
    void chatRequest<Conversation>("/conversations/active", { signal: controller.signal })
      .then((active) => {
        if (controller.signal.aborted) return;
        const replaced = applyActiveConversation(active);
        setLoadError(false);
        setAuthDenied(false);
        refreshDiagnostics();
        refreshEmotion();
        if (!replaced) catchUpMessages(false);
        void catchUpEvents();

        streamHandle = connectRealtimeStream({
          preference: transportPreference,
          getAfterSeq: () => trackerRef.current.lastSeq,
          getOwnerAfterSeq: () => trackerRef.current.lastOwnerSeq,
          onOpen: (transport) => {
            if (controller.signal.aborted) return;
            retryDelay.current = 1000;
            setActiveTransport(transport);
            setReconnecting(false);
            setConnection("연결됨");
            setSynced(false);
            setInboxSyncRevision((value) => value + 1);
            void checkCharacterGeneration();
            void refreshActiveConversation();
            refreshEphemeral();
            catchUpMessages(false);
            void catchUpEvents();
            refreshDiagnostics();
            refreshEmotion();
          },
          onEvent: (event) => {
            applyRealtimeEvent({ kind: "chat", event });
          },
          onSpeech: (speech) => {
            applyRealtimeEvent({ kind: "speech", event: speech });
          },
          onOwnerEvent: (event) => {
            applyRealtimeEvent({ kind: "owner", event });
          },
          onError: ({ transport, policyClosed, closed = false }) => {
            if (controller.signal.aborted) return;
            // Only a permanent policy closure ends the active speech generation.
            // Transient drops keep it open so reconnect can deliver remaining
            // speech chunks without a premature "음성 합성 결과가 없습니다." status.
            if (streamErrorFinalizesSpeech(policyClosed)) {
              textPerformanceRef.current?.completeGeneration();
            }
            setActiveTransport(null);
            setSynced(false);
            if (!navigator.onLine) {
              setReconnecting(false);
              setConnection("오프라인");
              return;
            }
            setReconnecting(true);
            setConnection("다시 연결 중");
            if (policyClosed) {
              // Verify whether the session was revoked before attempting reconnect.
              void chatRequest<Conversation>("/conversations/active", {
                signal: controller.signal,
              }).then(
                () => {
                  if (!controller.signal.aborted) scheduleReconnect();
                },
                (error: unknown) => {
                  if (controller.signal.aborted) return;
                  if (
                    error instanceof ChatRequestError &&
                    (error.status === 401 || error.status === 403)
                  ) {
                    handleUnauthorized(error.message);
                    return;
                  }
                  setConversation(undefined);
                  scheduleReconnect();
                },
              );
            } else if (transport === "ws" || closed) {
              // WebSocket does not auto-reconnect after transient drops (e.g. 1006),
              // and EventSource stays closed after HTTP 5xx errors.
              scheduleReconnect();
            }
          },
        });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const isAuthRequired = error instanceof ChatRequestError && error.status === 401;
        if (isAuthRequired) {
          handleUnauthorized(error.message);
          return;
        }
        setConversation(undefined);
        setActiveTransport(null);
        setLoadError(true);
        setSynced(false);
        setReconnecting(false);
        setConnection(!navigator.onLine ? "오프라인" : "연결 끊김");
        setNotice(
          !navigator.onLine
            ? "오프라인 상태입니다. 연결이 복구되면 자동으로 스트림과 이력을 동기화합니다."
            : error instanceof ChatRequestError
              ? error.message
              : "대화 서비스에 연결할 수 없습니다.",
        );
        if (shouldScheduleReconnectAfterLoadFailure(navigator.onLine, attempt)) scheduleReconnect();
      });

    return () => {
      controller.abort();
      streamHandle?.close();
      unsubscribeCharacterChanged();
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onCharacterVisibilityChange);
      }
      window.removeEventListener("online", onCharacterOnline);
      catchUpRef.current = () => {};
      clearTimeout(refreshTimer);
      clearTimeout(reconnectTimer);
      clearTimeout(diagnosticsTimer);
    };
  }, [attempt, transportPreference]);

  useEffect(() => {
    if (scrollNearEnd.current) {
      end.current?.scrollIntoView({ block: "end" });
    }
  }, [messages, partials]);

  const reconnect = useCallback(() => {
    retryDelay.current = 1000;
    setNotice("");
    setLoadError(false);
    setAuthDenied(false);
    setReconnecting(false);
    setConnection("연결 중");
    setSynced(false);
    setAttempt((previous) => previous + 1);
  }, []);

  function textPlayer(): VoicePlayer {
    if (!textPlayerRef.current) {
      textPlayerRef.current = new VoicePlayer(status => setVoiceStatus(status));
    }
    return textPlayerRef.current;
  }

  function textPerformance(): SpeechPerformance {
    if (!textPerformanceRef.current) {
      const player = textPlayer();
      const performance = new SpeechPerformance({
        player,
        owner: "text",
        onStatus: (status) => setVoiceStatus(status),
        publishCue: publishSpeechCue,
      });
      const generation = characterGenerationRef.current;
      if (generation.id !== null || generation.epoch !== null) {
        performance.setCharacterGeneration(generation.id, generation.epoch);
        player.begin();
      }
      textPerformanceRef.current = performance;
    }
    return textPerformanceRef.current;
  }

  function handleSpeechEvent(speech: SpeechEvent) {
    if (chatModeRef.current === "sfw") return;
    if (staleStreamIdsRef.current.has(speech.stream_id)) return;
    textPerformance().handleEvent({
      type: speech.type,
      payload: speech.payload,
    });
  }

  function resetConversationView() {
    trackerRef.current.resetConversation(0);
    activeIdentityRef.current = null;
    conversationEpochRef.current += 1;
    pending.current = null;
    cancelledTurnIdsRef.current.clear();
    const hadPlayback = textPerformanceRef.current?.abort("conversation_reset") ?? false;
    if (hadPlayback) setVoiceStatus("음성 재생 중지됨");
    setLastEventSeq(0);
    setMessages([]);
    setPartials({});
    setPartialWidgets({});
    setWidgetRailHidden(true);
    setCompletedTurn(null);
    setSynced(false);
    attachmentEpochRef.current += 1;
    setAttachments([]);
    setAwaitingTurnId(null);
    diagnosticsIssueRef.current = null;
    setConversation(undefined);
    setAttempt((previous) => previous + 1);
  }

  async function toggleEphemeral(next: boolean) {
    setEphemeralBusy(true);
    setNotice("");
    try {
      const status = next
        ? await startEphemeral(ephemeral?.recall_existing_memories ?? true)
        : await stopEphemeral();
      setEphemeral(status);
      resetConversationView();
    } catch (error) {
      setNotice(
        error instanceof ChatRequestError
          ? error.message
          : "임시 대화 상태를 변경할 수 없습니다.",
      );
    } finally {
      setEphemeralBusy(false);
    }
  }

  async function toggleEphemeralRecall(recall: boolean) {
    setEphemeralBusy(true);
    setNotice("");
    try {
      setEphemeral(await setEphemeralRecall(recall));
    } catch (error) {
      setNotice(
        error instanceof ChatRequestError
          ? error.message
          : "기존 기억 조회 설정을 변경할 수 없습니다.",
      );
    } finally {
      setEphemeralBusy(false);
    }
  }

  function changeSpeechOutput(enabled: boolean) {
    speechOutputRef.current = enabled;
    setSpeechOutput(enabled);
    if (!enabled) {
      const performance = textPerformanceRef.current;
      const hadPlayback = performance
        ? performance.suppress("speech_disabled")
        : (textPlayerRef.current?.stop() ?? false);
      if (hadPlayback) setVoiceStatus("음성 재생 중지됨");
      void chatRequest("/speech/output", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: false }),
      }).catch(() => {});
    } else if (isSpeechEnabledMode(chatModeRef.current)) {
      textPerformanceRef.current?.resume();
    }
  }

  async function attachFiles(fileList: FileList | null) {
    const files = Array.from(fileList ?? []);
    if (files.length === 0 || attaching || !conversation || isVoiceMode(chatModeRef.current)) return;
    const uploadEpoch = attachmentEpochRef.current;
    setAttaching(true);
    setNotice("");
    let count = attachments.length;
    try {
      for (const file of files) {
        const invalid = validateAttachmentFile(file, attachmentLimits);
        if (invalid) {
          setNotice(invalid);
          continue;
        }
        if (!canAttachMore(attachmentLimits, count)) {
          setNotice("한 메시지에 첨부할 수 있는 파일 수를 초과했습니다.");
          break;
        }
        const uploaded = await uploadAttachment(file);
        if (uploadEpoch !== attachmentEpochRef.current || isVoiceMode(chatModeRef.current)) {
          await deleteAttachment(uploaded.id).catch(() => {});
          break;
        }
        count += 1;
        setAttachments((previous) => [...previous, uploaded]);
      }
    } catch (error) {
      if (uploadEpoch === attachmentEpochRef.current && !isVoiceMode(chatModeRef.current)) {
        setNotice(
          error instanceof ChatRequestError ? error.message : "첨부 파일을 올리지 못했습니다.",
        );
      }
    } finally {
      setAttaching(false);
    }
  }

  async function removeAttachment(attachmentId: string) {
    setNotice("");
    try {
      await deleteAttachment(attachmentId);
      setAttachments((previous) => previous.filter((item) => item.id !== attachmentId));
    } catch (error) {
      setNotice(
        error instanceof ChatRequestError ? error.message : "첨부 파일을 삭제하지 못했습니다.",
      );
    }
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || sending || awaitingTurnId || attaching || !conversation) return;
    if (isVoiceMode(chatModeRef.current)) return;
    setCompletedTurn(null);
    setVoiceCancel(value => value + 1);
    const performance = textPerformance();
    const player = textPlayer();
    performance.beginTurn();
    player.begin();
    if (!isSpeechEnabledMode(chatModeRef.current)) performance.suppress("sfw");
    const speechRequested = isSpeechEnabledMode(chatMode) && speechOutputRef.current;
    if (speechRequested) player.prepare();
    const attachmentIds = attachments.map((item) => item.id);
    const samePending =
      pending.current?.text === text &&
      pending.current.attachmentIds.join(",") === attachmentIds.join(",");
    let submission = samePending
      ? pending.current!
      : { text, key: crypto.randomUUID(), attachmentIds };
    pending.current = submission;
    const epoch = conversationEpochRef.current;
    setSending(true);
    setNotice("");
    try {
      let fallbackNotice = "";
      if (capture.status === "active") {
        let visionReady = visionAvailable;
        if (visionReady === false) {
          visionReady = await refreshVisionCapabilities();
        }
        if (!visionReady) {
          fallbackNotice = VISION_UNAVAILABLE_MESSAGE;
        } else {
          const outcome = await capture.captureFrameForTurn({
            conversationId: conversation.id,
            turnIdempotencyKey: submission.key,
          });
          if (!outcome.ok) {
            submission = { ...submission, key: crypto.randomUUID() };
            pending.current = submission;
            if (outcome.errorCode === "vision_unavailable") {
              setVisionAvailable(false);
              fallbackNotice = VISION_UNAVAILABLE_MESSAGE;
            } else {
              fallbackNotice = VISION_FAILURE_MESSAGE;
            }
          }
        }
      }
      if (epoch !== conversationEpochRef.current) return;
      const turn = await chatRequest<{ id: string; state: TurnState }>("/turns", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": submission.key },
        body: JSON.stringify({
          text,
          speech: speechRequested,
          mode: toServerChatMode(chatMode),
          attachment_ids: submission.attachmentIds,
        }),
      });
      pending.current = null;
      if (epoch !== conversationEpochRef.current) return;
      if (cancelledTurnIdsRef.current.has(turn.id)) return;
      if (isSpeechEnabledMode(chatModeRef.current) && speechOutputRef.current) {
        performance.beginGeneration(turn.id);
      }
      if (fallbackNotice) setNotice(fallbackNotice);
      scrollNearEnd.current = true;
      catchUpRef.current(false);
      if (turn.state === "queued" || turn.state === "running") {
        setAwaitingTurnId(turn.id);
      } else if (turn.state === "succeeded") {
        setDraft("");
        setAttachments([]);
      }
    } catch (error) {
      setNotice(
        error instanceof ChatRequestError
          ? error.message
          : "전송 결과를 확인할 수 없습니다. 다시 보내 주세요.",
      );
    } finally {
      setSending(false);
    }
  }

  // Keep the submitted message until the reply arrives; failed/cancelled turns stay editable.
  useEffect(() => {
    if (!awaitingTurnId) return;
    const tracked = trackerRef.current.states[awaitingTurnId];
    const trackedOutcome =
      tracked === "succeeded" || tracked === "failed" || tracked === "cancelled"
        ? tracked
        : "pending";
    const outcome =
      trackedOutcome !== "pending" ? trackedOutcome : turnOutcome(messages, awaitingTurnId);
    if (outcome === "pending") return;
    setAwaitingTurnId(null);
    if (outcome === "succeeded") {
      setDraft("");
      setAttachments([]);
    }
  }, [awaitingTurnId, messages, lastEventSeq]);

  async function cancel(turn: string) {
    setVoiceCancel(value => value + 1);
    cancelledTurnIdsRef.current.add(turn);
    if (awaitingTurnId) cancelledTurnIdsRef.current.add(awaitingTurnId);
    const performance = textPerformance();
    if (awaitingTurnId) performance.discardGeneration(awaitingTurnId);
    if (turn !== awaitingTurnId) performance.discardGeneration(turn);
    const hadPlayback = performance.abort("cancelled");
    if (hadPlayback) setVoiceStatus("음성 재생 중지됨");
    setCancelling((previous) => [...previous, turn]);
    try {
      const result = await chatRequest<{ state: string }>(`/turns/${turn}/cancellation`, {
        method: "PUT",
      });
      if (result.state !== "running") {
        setCancelling((previous) => previous.filter((id) => id !== turn));
      }
    } catch (error) {
      setNotice(error instanceof ChatRequestError ? error.message : "응답을 중지할 수 없습니다.");
      setCancelling((previous) => previous.filter((id) => id !== turn));
    }
  }

  const replies = new Map(
    messages.filter((message) => message.role === "assistant").map((message) => [message.turn_id, message]),
  );
  const turns = messages.filter((message) => message.role === "user");
  const latestTurn = turns[turns.length - 1];
  const reply = latestTurn ? replies.get(latestTurn.turn_id) : undefined;
  const inProgress = latestTurn?.state === "queued" || latestTurn?.state === "running";
  const partial = latestTurn && inProgress ? partials[latestTurn.turn_id] : undefined;
  const partialWidgetList =
    latestTurn && inProgress ? partialWidgets[latestTurn.turn_id] : undefined;
  const activeCompletedTurn = activeCompletedTurnSnapshot(completedTurn, messages);
  const hasCompletedReplyContent =
    activeCompletedTurn !== null &&
    (activeCompletedTurn.text.trim().length > 0 || activeCompletedTurn.widgetParts.length > 0);
  const completedReply: Message | undefined =
    activeCompletedTurn && hasCompletedReplyContent && latestTurn?.turn_id === activeCompletedTurn.turnId
      ? {
          id: `completed-${activeCompletedTurn.turnId}`,
          conversation_id: conversation?.id,
          turn_id: activeCompletedTurn.turnId,
          sequence: latestTurn.sequence,
          role: "assistant",
          text: activeCompletedTurn.text,
          state: "succeeded",
          error_code: null,
          created_at: latestTurn.created_at,
          parts: [
            ...(activeCompletedTurn.text
              ? [{ type: "text" as const, text: activeCompletedTurn.text }]
              : []),
            ...activeCompletedTurn.widgetParts,
          ],
        }
      : undefined;
  // Keep the previous reply visible until the new turn's partial or final reply arrives.
  // After chat.completed the streaming snapshot stays visible until the REST assistant row merges.
  const displayedReply =
    completedReply ??
    reply ??
    (inProgress && !partial
      ? previousAssistantReply(messages, latestTurn?.turn_id)
      : undefined);

  // Sticky widget rail: stream partial widgets, otherwise keep the latest succeeded reply's
  // widgets until a new widget set arrives. Cancelled/failed turns never populate the rail.
  const resolvedWidgetRail = useMemo(
    () =>
      resolveWidgetRail(
        messages,
        partialWidgetList,
        activeCompletedTurn,
        latestTurn?.turn_id,
      ),
    [messages, partialWidgetList, activeCompletedTurn, latestTurn?.turn_id],
  );
  const widgetRailParts = widgetRailHidden ? [] : resolvedWidgetRail.parts;
  const widgetRailSetKey = widgetRailHidden ? null : resolvedWidgetRail.setKey;

  const baseAvatarMotion: AvatarMotionState =
    Object.keys(partials).length > 0 || turns.some((turn) => turn.state === "running")
      ? "speaking"
      : turns.some((turn) => turn.state === "queued")
        ? "thinking"
        : latestTurn?.state === "failed"
          ? "error"
          : "idle";
  const avatarMotion: AvatarMotionState =
    baseAvatarMotion === "idle" && emotion
      ? idleMotionFromPlan(emotion.expression)
      : baseAvatarMotion;

  useEffect(() => {
    setCompletedTurn((previous) =>
      previous && hasSucceededAssistantReply(messages, previous.turnId) ? null : previous,
    );
  }, [messages]);

  const connected = connection === "연결됨";
  const connectionLabel = connected ? "정상" : connection;
  const connectionInfo = { label: connectionLabel, connected };
  const offlineCapabilities = {
    secureContext: typeof window !== "undefined" && window.isSecureContext,
    serviceWorkerSupported:
      typeof navigator !== "undefined" && "serviceWorker" in navigator,
  };
  const replyStateTag: ReplyStateTag = !connected && connection !== "연결 중"
    ? "disconnected"
    : partial
      ? "partial"
      : latestTurn?.state === "cancelled"
        ? "cancelled"
        : latestTurn?.state === "failed"
          ? "failed"
          : displayedReply
            ? "final"
            : "idle";

  const companionAsyncState: AsyncUiState = authDenied
    ? "denied"
    : !online && messages.length > 0
      ? "stale"
      : loadError
        ? "error"
        : !conversation
          ? "loading"
          : backendMode === "degraded"
            ? "degraded"
            : !connected && messages.length > 0
              ? "stale"
              : turns.length === 0
                ? "empty"
                : "ready";

  const titleSource = (latestTurn?.text ?? conversation?.persona_name ?? "대화")
    .replace(/\s+/g, " ")
    .trim();
  const chatTitle =
    titleSource.length > 30 ? `${titleSource.slice(0, 29)}…` : titleSource || "대화";
  const micCaption = voiceStatus.includes("녹음") ? "마이크 활성" : "마이크 꺼짐";
  const evidenceCount = (displayedReply?.parts ?? []).filter((part) => part.type === "widget").length;
  const speechEnabledEffective = isSpeechEnabledMode(chatMode) && speechOutput;
  const composerBusy = sending || awaitingTurnId !== null;
  const availabilityNoticeRows = !online
    ? offlineAvailabilityRows(availability)
    : availability
      ? availabilityRows(availability)
      : [];
  const showAvailabilityNotice = !online || hasExternalLimit(availability);

  function scrollNearEndHandler(currentTarget: HTMLElement) {
    scrollNearEnd.current =
      currentTarget.scrollHeight - currentTarget.scrollTop - currentTarget.clientHeight < 120;
  }

  return (
    <>
      <PdaShell
        className="pda-layout"
        dataRoute={route.kind}
        dataChatMode={chatMode}
        leading={
          <a href="#main-content" className="skip-link">
            본문으로 건너뛰기
          </a>
        }
        sidebar={{
          active: routeNav.main,
          collapsed: sidebarCollapsed,
          onToggleCollapse: toggleSidebar,
          onNavigate: navigateTo,
          connection: connectionInfo,
          pwaOpen: pwaPanelOpen,
          onOpenPwa: () => setPwaPanelOpen(true),
        }}
        tabBar={{ active: routeNav.mobile, onNavigate: navigateTo, connection: connectionInfo }}
      >

      <main
        id="main-content"
        className={`companion${route.kind !== "companion" ? " companion-history" : ""}`}
        data-async-state={companionAsyncState}
        data-reply-state={replyStateTag}
      >
        <EmergencyBanner banner={emergencyBanner} />
        {route.kind === "memories" ? (
          <MemoryView />
        ) : route.kind === "inbox" || route.kind === "notification" ? (
          <InboxView
            notificationId={
              route.kind === "notification" ? route.notificationId : undefined
            }
            online={online}
            backendMode={backendMode}
            syncRevision={inboxSyncRevision}
          />
        ) : route.kind === "agentic-tasks" || route.kind === "agentic-task" ? (
          <AgenticTasksView
            taskId={route.kind === "agentic-task" ? route.taskId : undefined}
            online={online}
            backendMode={backendMode}
          />
        ) : route.kind === "infra" || route.kind === "incident" || route.kind === "infra-target" ? (
          <InfraView
            incidentId={route.kind === "incident" ? route.incidentId : undefined}
            targetId={route.kind === "infra-target" ? route.targetId : undefined}
            online={online}
            backendMode={backendMode}
            availability={availability}
          />
        ) : route.kind === "knowledge" ? (
          knowledgeCharacter?.error ? (
            <p role="alert" data-async-state={knowledgeCharacter.error.state}>{knowledgeCharacter.error.message}</p>
          ) : knowledgeCharacter ? (
            <KnowledgeView key={knowledgeCharacter.id ?? "shared"} activeCharacterId={knowledgeCharacter.id} />
          ) : (
            <p role="status" data-async-state="loading">활성 캐릭터를 확인하는 중입니다.</p>
          )
        ) : route.kind === "history" || route.kind === "conversation" ? (
          <HistoryView
            conversationId={route.kind === "conversation" ? route.conversationId : undefined}
            online={online}
            backendMode={backendMode}
            onReturnToActive={() => navigateTo("/app")}
          />
        ) : route.kind === "ready" ? (
          <ReadySoonView title={route.title} />
        ) : (
          <>
            <ChatTopBar
              title={chatTitle}
              mode={chatMode}
              onModeChange={changeChatMode}
              speechEnabled={speechOutput}
              onToggleSpeech={() => changeSpeechOutput(!speechOutput)}
              ephemeralActive={Boolean(ephemeral?.active)}
              onToggleEphemeral={() => void toggleEphemeral(!ephemeral?.active)}
              ephemeralBusy={ephemeralBusy || !online || authDenied || !conversation}
              connected={connected}
            />
            <video
              ref={captureVideoRef}
              className="capture-video"
              autoPlay
              playsInline
              muted
              aria-hidden="true"
              tabIndex={-1}
            />
            {ephemeral?.active && (
              <section className="ephemeral-bar" data-active="true" aria-label="임시 대화">
                <Badge tone="info">
                  임시 대화 · 저장·학습 안 함 ·{" "}
                  {Math.max(1, Math.round(ephemeral.ttl_seconds / 60))}분 후 종료
                </Badge>
                <label className="ephemeral-recall">
                  <input
                    type="checkbox"
                    checked={ephemeral.recall_existing_memories}
                    disabled={ephemeralBusy}
                    onChange={(event) => void toggleEphemeralRecall(event.target.checked)}
                  />
                  기존 기억 조회
                </label>
              </section>
            )}
            {(backendMode === "degraded" || slotBlocked !== null) && (
              <div className="state-banner state-banner-degraded" role="alert">
                <span>
                  {slotBlocked
                    ? "응답을 준비하지 못했습니다. AI 설정에서 연결 상태를 확인해 주세요."
                    : "응답이 지연될 수 있습니다. 잠시 후 다시 시도해 주세요."}
                </span>
                {slotBlocked && (
                  <Button size="sm" onClick={() => navigateTo("/settings/providers")}>
                    AI 설정
                  </Button>
                )}
              </div>
            )}
            {showAvailabilityNotice && availabilityNoticeRows.length > 0 && (
              <div className="state-banner availability-banner">
                <span>제한</span>
                <AvailabilityList rows={availabilityNoticeRows} />
              </div>
            )}
            {companionAsyncState === "stale" && (
              <div className="state-banner state-banner-stale" role="alert">
                <span>
                  {online
                    ? "실시간 연결이 끊겨 최신 상태가 아닐 수 있습니다."
                    : "오프라인 · 정적 앱 화면과 마지막 동기화 상태를 표시 중입니다."}
                </span>
                <Button size="sm" onClick={reconnect}>
                  다시 연결
                </Button>
              </div>
            )}

            <div className="chat-workspace" data-mode={chatMode} ref={chatWorkspaceRef}>
              {isSpeechEnabledMode(chatMode) && (
                <section className="companion-stage" aria-label="캐릭터 스테이지">
                  <AvatarStage
                    character={activeCharacterBundle ?? conversation?.character}
                    motionState={avatarMotion}
                    expressionPlan={emotion?.expression ?? null}
                    expressionIntensity={expressionIntensity}
                    voiceAvailable={voiceAvailable}
                    personaName={activeCharacterBundle?.name ?? conversation?.persona_name ?? "Main"}
                    externalGaze={captureGaze}
                  />
                </section>
              )}
              <div className="chat-pane" ref={chatPaneRef}>
                <ChatSheetHandle
                  workspaceRef={chatWorkspaceRef}
                  paneRef={chatPaneRef}
                  enabled={isSpeechEnabledMode(chatMode)}
                />
                <header className="drawer-header">
                  <div className="drawer-title-group">
                    <h2>대화</h2>
                    {evidenceCount > 0 && <Badge tone="neutral">근거 {evidenceCount}건</Badge>}
                  </div>
                  <button
                    type="button"
                    className="drawer-collapse-button"
                    aria-expanded={!drawerCollapsed}
                    onClick={() => setDrawerCollapsed((value) => !value)}
                  >
                    {drawerCollapsed ? "펼치기" : "접기"}
                    <ChevronRightIcon />
                  </button>
                </header>
                <div
                  className="pane-scroll"
                  onScroll={({ currentTarget }) => scrollNearEndHandler(currentTarget)}
                >
                  <section
                    className={`chat-drawer${drawerCollapsed ? " chat-drawer-collapsed" : ""}`}
                    aria-label="응답 내용"
                    tabIndex={0}
                    onScroll={({ currentTarget }) => scrollNearEndHandler(currentTarget)}
                  >
                    <ChatMessages
                      latestTurn={latestTurn}
                      reply={displayedReply}
                      partial={partial}
                      inProgress={inProgress}
                      cancelling={cancelling}
                      onCancel={(turnId) => void cancel(turnId)}
                      authDenied={authDenied}
                      loadError={loadError}
                      conversation={conversation}
                      onReconnect={reconnect}
                    />
                    <div ref={end} />
                  </section>
                  <aside className="widget-rail" aria-label="위젯">
                    <WidgetScreen parts={widgetRailParts} setKey={widgetRailSetKey} />
                  </aside>
                </div>
                <ChatComposer
                  notice={notice}
                  draft={draft}
                  onDraftChange={setDraft}
                  onSubmit={(event) => void send(event)}
                  conversation={conversation}
                  busy={composerBusy}
                  chatMode={chatMode}
                  micCaption={micCaption}
                  retentionDays={retentionDays}
                  attachments={{
                    items: attachments,
                    limits: attachmentLimits,
                    attaching,
                    onFiles: (files) => void attachFiles(files),
                    onRemove: (attachmentId) => void removeAttachment(attachmentId),
                  }}
                  voice={{
                    disabled: !online || authDenied || !conversation || chatMode === "sfw",
                    cancelSignal: voiceCancel,
                    speechEnabled: speechEnabledEffective,
                    mode: chatMode,
                    status: voiceStatus,
                    onStatus: setVoiceStatus,
                  }}
                  capture={{
                    status: capture.status,
                    kind: capture.kind,
                    stoppedKind: lastStoppedCaptureKind,
                    capabilities: captureCapabilities,
                    maskSensitiveAreas: capture.maskSensitiveAreas,
                    onMaskSensitiveAreasChange: capture.setMaskSensitiveAreas,
                    onStart: (kind) => {
                      if (!conversation || !online || authDenied || isVoiceMode(chatMode)) return;
                      void refreshVisionCapabilities();
                      void capture.start(kind);
                    },
                    onStop: () => capture.stop(),
                  }}
                />
              </div>
            </div>
          </>
        )}
      </main>

      </PdaShell>

      <PwaStatusPanel
        open={pwaPanelOpen}
        swRegistration={swRegistrationRef.current}
        onClose={() => setPwaPanelOpen(false)}
        installInfo={installInfo}
        onInstall={handleInstallPwa}
        installing={installing}
        installFeedback={installFeedback}
        swRegistered={swRegistered}
        swUpdateAvailable={swUpdateAvailable}
        onApplySwUpdate={handleApplySwUpdate}
        online={online}
        connected={connected}
        synced={synced}
        reconnecting={reconnecting}
        capabilities={offlineCapabilities}
        connectionLabel={connection}
        activeTransport={activeTransport}
        transportPreference={transportPreference}
        onTransportChange={(next) => {
          setTransportPreference(next);
          setSynced(false);
          setAttempt((previous) => previous + 1);
        }}
        backendMode={backendMode}
        onResync={reconnect}
      />
    </>
  );
}
