import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { AvatarMotionState } from "@pda/live2d-adapter";
import { AvatarStage } from "./AvatarStage";
import {
  attachmentContentPath,
  chatRequest,
  ChatRequestError,
  deleteAttachment,
  readAttachmentLimits,
  readDiagnostics,
  readEphemeralStatus,
  readEventsSince,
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
  WidgetPart,
} from "./chat";
import {
  ATTACHMENT_KIND_LABELS,
  attachmentAcceptValue,
  attachmentStatusLabel,
  canAttachMore,
  formatAttachmentExpiry,
  formatAttachmentSize,
  validateAttachmentFile,
} from "./attachments.ts";
import { MessageContent, WidgetScreen } from "./MessageContent";
import { detectBlockedSlot } from "./slotDiagnostics";
import type { BlockedSlotNotice } from "./slotDiagnostics";
import { HistoryView } from "./HistoryView";
import type { AsyncUiState } from "./HistoryView";
import { InboxView } from "./InboxView.tsx";
import { MemoryView } from "./MemoryView";
import { KnowledgeView, useKnowledgeCharacter } from "./KnowledgeView";
import { idleMotionFromPlan } from "./emotion.ts";
import { readEmotionState } from "./emotionApi.ts";
import type { EmotionSnapshot } from "./emotion.ts";
import { useExpressionIntensity } from "./useExpressionIntensity";
import { MathText } from "./MathRenderer";
import {
  mainNavIdForRoute,
  mobileTabIdForRoute,
  navigateTo,
  notifyAuthDenied,
  parseAppRoute,
  usePathname,
} from "./navigation";
import {
  detectInstallSupport,
  readCurrentInstallEnvironment,
  registerAppServiceWorker,
} from "./pwa";
import type { BeforeInstallPromptEvent } from "./pwa";
import { PwaStatusPanel } from "./PwaStatusPanel";
import {
  connectRealtimeStream,
  mergeMessages,
  RealtimeEventTracker,
} from "./realtime";
import type { RealtimeTransport, SpeechEvent, TransportPreference } from "./realtime";
import { speechChunkAudio, voiceFailedMessage } from "./voice";
import { VoicePlayer } from "./voicePlayer";
import { VoiceControls } from "./VoiceControls";
import { ChatTopBar, AppSidebar, MobileTabBar, ReadySoonView } from "./ui/shell";
import { Badge, Button, CompanionAvatar } from "./ui/primitives";
import {
  ChevronRightIcon,
  PaperclipIcon,
  ScreenShareIcon,
} from "./ui/icons";

type ReplyStateTag = "idle" | "partial" | "final" | "cancelled" | "failed" | "disconnected";
type ChatMode = "normal" | "sfw";

const CHAT_MODE_KEY = "pda:chat-mode";
const SIDEBAR_COLLAPSED_KEY = "pda:sidebar-collapsed";

function readChatMode(): ChatMode {
  if (typeof window === "undefined") return "normal";
  try {
    return window.localStorage.getItem(CHAT_MODE_KEY) === "sfw" ? "sfw" : "normal";
  } catch {
    return "normal";
  }
}

function writeChatMode(mode: ChatMode): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(CHAT_MODE_KEY, mode);
  } catch {
    // Device-local preference; ignore storage failures.
  }
}

function readSidebarCollapsed(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "true";
  } catch {
    return false;
  }
}

function writeSidebarCollapsed(collapsed: boolean): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? "true" : "false");
  } catch {
    // Device-local preference; ignore storage failures.
  }
}

export function App() {
  const pathname = usePathname();
  const route = parseAppRoute(pathname);
  const knowledgeCharacter = useKnowledgeCharacter(route.kind === "knowledge");

  const [conversation, setConversation] = useState<Conversation>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [partials, setPartials] = useState<Record<string, string>>({});
  const [partialWidgets, setPartialWidgets] = useState<Record<string, WidgetPart[]>>({});
  const [connection, setConnection] = useState("연결 중");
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
  const [sidebarCollapsed, setSidebarCollapsed] = useState(readSidebarCollapsed);
  const [drawerCollapsed, setDrawerCollapsed] = useState(false);
  const [retentionDays, setRetentionDays] = useState(30);
  const [sending, setSending] = useState(false);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [attachmentLimits, setAttachmentLimits] = useState<AttachmentLimits | null>(null);
  const [attachConsent, setAttachConsent] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [cancelling, setCancelling] = useState<string[]>([]);
  const [loadError, setLoadError] = useState(false);
  const [authDenied, setAuthDenied] = useState(false);
  const [online, setOnline] = useState(() =>
    typeof navigator === "undefined" ? true : navigator.onLine,
  );
  const [backendMode, setBackendMode] = useState<"normal" | "degraded" | "unknown">("unknown");
  const [slotBlocked, setSlotBlocked] = useState<BlockedSlotNotice | null>(null);
  const [emotion, setEmotion] = useState<EmotionSnapshot | null>(null);
  const [voiceAvailable, setVoiceAvailable] = useState(true);
  const [ephemeral, setEphemeral] = useState<EphemeralStatus | null>(null);
  const [ephemeralBusy, setEphemeralBusy] = useState(false);
  const { intensity: expressionIntensity } = useExpressionIntensity();

  // PWA state
  const [pwaPanelOpen, setPwaPanelOpen] = useState(false);
  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  const [installing, setInstalling] = useState(false);
  const [installFeedback, setInstallFeedback] = useState("");
  const [swRegistered, setSwRegistered] = useState(false);
  const [swUpdateAvailable, setSwUpdateAvailable] = useState(false);
  const swRegistrationRef = useRef<ServiceWorkerRegistration | null>(null);

  const trackerRef = useRef(new RealtimeEventTracker());
  const messagesRef = useRef<Message[]>([]);
  messagesRef.current = messages;
  const speechOutputRef = useRef(true);
  const textPlayerRef = useRef<VoicePlayer | null>(null);
  const pending = useRef<{ text: string; key: string; attachmentIds: string[] } | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const scrollNearEnd = useRef(true);
  const retryDelay = useRef(1000);

  useEffect(() => {
    setChatMode(readChatMode());
    setSidebarCollapsed(readSidebarCollapsed());
  }, []);

  function changeChatMode(mode: ChatMode) {
    setChatMode(mode);
    writeChatMode(mode);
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
    void fetch("/api/v1/voice/capabilities", {
      cache: "no-store",
      signal: controller.signal,
    })
      .then((response) => (response.ok ? response.json() : null))
      .then((value: { tts?: { available?: boolean } } | null) => {
        if (controller.signal.aborted) return;
        if (typeof value?.tts?.available === "boolean") {
          setVoiceAvailable(value.tts.available);
        }
      })
      .catch(() => {});
    return () => controller.abort();
  }, []);

  // Register Service Worker & listen to PWA install prompt and network online/offline events.
  useEffect(() => {
    const onOnline = () => {
      setOnline(true);
      setNotice("");
      setAttempt((previous) => previous + 1);
    };
    const onOffline = () => {
      setOnline(false);
      setActiveTransport(null);
      setConnection("오프라인");
    };
    const onBeforeInstallPrompt = (event: Event) => {
      event.preventDefault();
      setInstallPrompt(event as BeforeInstallPromptEvent);
    };
    const onAppInstalled = () => {
      setInstallPrompt(null);
      setInstallFeedback("PWA가 이 기기에 설치되었습니다.");
    };

    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    window.addEventListener("beforeinstallprompt", onBeforeInstallPrompt);
    window.addEventListener("appinstalled", onAppInstalled);

    let active = true;
    void registerAppServiceWorker(() => {
      if (active) setSwUpdateAvailable(true);
    }).then((registration) => {
      if (!active || !registration) return;
      swRegistrationRef.current = registration;
      setSwRegistered(true);
    });

    return () => {
      active = false;
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      window.removeEventListener("beforeinstallprompt", onBeforeInstallPrompt);
      window.removeEventListener("appinstalled", onAppInstalled);
    };
  }, []);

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

  // Retention summary shown in the composer caption ("원문 N일 보관").
  useEffect(() => {
    const controller = new AbortController();
    void readRetention(controller.signal).then(
      (setting) => {
        if (!controller.signal.aborted && Number.isFinite(setting.retention_days)) {
          setRetentionDays(setting.retention_days);
        }
      },
      () => {
        // Retention settings are optional in isolated fixtures.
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
    let generation = 0;

    const handleUnauthorized = (message: string) => {
      streamHandle?.close();
      trackerRef.current?.reset();
      setLastEventSeq(0);
      setConversation(undefined);
      setMessages([]);
      setPartials({});
      setPartialWidgets({});
      setEmotion(null);
      setActiveTransport(null);
      setLoadError(true);
      setAuthDenied(true);
      setConnection("인증 필요");
      setNotice(message);
      notifyAuthDenied();
    };

    const scheduleReconnect = () => {
      if (!navigator.onLine) {
        setConnection("오프라인");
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

    const catchUpMessages = (fullSync: boolean) => {
      clearTimeout(refreshTimer);
      const current = ++generation;
      refreshTimer = setTimeout(() => {
        const hasPendingState = messagesRef.current.some(
          (item) => item.state === "queued" || item.state === "running",
        );
        const lastMessageSeq =
          fullSync || hasPendingState || messagesRef.current.length === 0
            ? 0
            : messagesRef.current[messagesRef.current.length - 1].sequence;
        void readMessages(controller.signal, lastMessageSeq).then(
          (incoming) => {
            if (controller.signal.aborted || current !== generation) return;
            setMessages((previous) =>
              lastMessageSeq === 0 ? incoming : mergeMessages(previous, incoming),
            );
          },
          (error: unknown) => {
            if (controller.signal.aborted) return;
            if (error instanceof ChatRequestError && error.status === 401) {
              handleUnauthorized(error.message);
              return;
            }
            setNotice("대화 이력을 불러올 수 없습니다.");
          },
        );
      }, 80);
    };

    const catchUpEvents = async () => {
      try {
        const missed = await readEventsSince(trackerRef.current!.lastSeq, controller.signal);
        if (controller.signal.aborted || missed.length === 0) return;
        let sawLifecycle = false;
        for (const event of missed) {
          const result = trackerRef.current!.apply(event);
          if (!result.applied) continue;
          if (result.terminal) {
            sawLifecycle = true;
            setCancelling((previous) => previous.filter((turn) => turn !== result.streamId));
          } else if (event.type !== "chat.delta" && event.type !== "chat.voice") {
            sawLifecycle = true;
          }
        }
        setLastEventSeq(trackerRef.current!.lastSeq);
        setPartials(trackerRef.current!.partials);
        setPartialWidgets(trackerRef.current!.parts);
        if (sawLifecycle) {
          catchUpMessages(false);
          refreshDiagnostics();
          refreshEmotion();
        }
      } catch (error: unknown) {
        if (controller.signal.aborted) return;
        if (error instanceof ChatRequestError && error.status === 401) {
          handleUnauthorized(error.message);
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
          clearTimeout(diagnosticsTimer);
          if (diag.mode === "degraded" || blocked) {
            diagnosticsTimer = setTimeout(refreshDiagnostics, 4000);
          }
        })
        .catch(() => {
          // Diagnostics endpoint is optional in isolated fixtures.
        });
    };

    void chatRequest<Conversation>("/conversations/active", { signal: controller.signal })
      .then((active) => {
        if (controller.signal.aborted) return;
        setConversation(active);
        setLoadError(false);
        setAuthDenied(false);
        refreshDiagnostics();
        refreshEmotion();
        catchUpMessages(false);
        void catchUpEvents();

        streamHandle = connectRealtimeStream({
          preference: transportPreference,
          getAfterSeq: () => trackerRef.current!.lastSeq,
          onOpen: (transport) => {
            if (controller.signal.aborted) return;
            retryDelay.current = 1000;
            setActiveTransport(transport);
            setConnection("연결됨");
            catchUpMessages(false);
            void catchUpEvents();
            refreshDiagnostics();
            refreshEmotion();
          },
          onEvent: (event) => {
            if (controller.signal.aborted) return;
            const result = trackerRef.current!.apply(event);
            if (!result.applied) return;
            setLastEventSeq(trackerRef.current!.lastSeq);
            setPartials(trackerRef.current!.partials);
            setPartialWidgets(trackerRef.current!.parts);
            if (result.terminal) {
              setCancelling((previous) => previous.filter((turn) => turn !== result.streamId));
            }
            if (event.type !== "chat.delta" && event.type !== "chat.voice") {
              catchUpMessages(false);
              refreshEmotion();
            }
            if (result.terminal) {
              refreshDiagnostics();
            }
          },
          onSpeech: (speech) => {
            if (controller.signal.aborted) return;
            handleSpeechEvent(speech);
          },
          onError: ({ transport, policyClosed }) => {
            if (controller.signal.aborted) return;
            setActiveTransport(null);
            if (!navigator.onLine) {
              setConnection("오프라인");
              return;
            }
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
                  if (error instanceof ChatRequestError && error.status === 401) {
                    handleUnauthorized(error.message);
                    return;
                  }
                  setConversation(undefined);
                  scheduleReconnect();
                },
              );
            } else if (transport === "ws") {
              // Unlike EventSource, WebSocket does not auto-reconnect after transient drops (e.g. 1006).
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
        setConnection(!navigator.onLine ? "오프라인" : "연결 끊김");
        setNotice(
          !navigator.onLine
            ? "오프라인 상태입니다. 연결이 복구되면 자동으로 스트림과 이력을 동기화합니다."
            : error instanceof ChatRequestError
              ? error.message
              : "대화 서비스에 연결할 수 없습니다.",
        );
        if (attempt > 0 && navigator.onLine) scheduleReconnect();
      });

    return () => {
      controller.abort();
      streamHandle?.close();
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
    setConnection("연결 중");
    setAttempt((previous) => previous + 1);
  }, []);

  function textPlayer(): VoicePlayer {
    if (!textPlayerRef.current) {
      textPlayerRef.current = new VoicePlayer(status => setVoiceStatus(status));
    }
    return textPlayerRef.current;
  }

  function handleSpeechEvent(speech: SpeechEvent) {
    const player = textPlayerRef.current;
    if (!player) return;
    if (speech.type === "speech.chunk") {
      const chunk = speechChunkAudio(speech.payload);
      if (chunk !== null) player.play(chunk.audio, chunk.sampleRate);
    } else if (speech.type === "speech.completed") {
      if (speech.payload.skipped !== true) player.complete();
    } else if (speech.type === "speech.stopped") {
      player.stop("음성 재생 중지됨");
    } else if (speech.type === "voice.failed") {
      player.stop(voiceFailedMessage(speech.payload));
    }
  }

  function resetConversationView() {
    trackerRef.current?.reset();
    setLastEventSeq(0);
    setMessages([]);
    setPartials({});
    setPartialWidgets({});
    setAttachments([]);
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
      const hadPlayback = textPlayerRef.current?.stop() ?? false;
      if (hadPlayback) setVoiceStatus("음성 재생 중지됨");
      void chatRequest("/speech/output", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: false }),
      }).catch(() => {});
    }
  }

  async function attachFiles(fileList: FileList | null) {
    const files = Array.from(fileList ?? []);
    if (files.length === 0 || attaching || !conversation) return;
    if (!attachConsent) {
      setNotice("첨부 파일 분석과 전송에 동의해야 첨부할 수 있습니다.");
      return;
    }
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
        const uploaded = await uploadAttachment(file, attachConsent);
        count += 1;
        setAttachments((previous) => [...previous, uploaded]);
      }
    } catch (error) {
      setNotice(
        error instanceof ChatRequestError ? error.message : "첨부 파일을 올리지 못했습니다.",
      );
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
    if (!text || sending || attaching || !conversation) return;
    setVoiceCancel(value => value + 1);
    const player = textPlayer();
    player.begin();
    const speechRequested = chatMode === "normal" && speechOutputRef.current;
    if (speechRequested) player.prepare();
    const attachmentIds = attachments.map((item) => item.id);
    const samePending =
      pending.current?.text === text &&
      pending.current.attachmentIds.join(",") === attachmentIds.join(",");
    const submission = samePending
      ? pending.current!
      : { text, key: crypto.randomUUID(), attachmentIds };
    pending.current = submission;
    setSending(true);
    setNotice("");
    try {
      await chatRequest("/turns", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": submission.key },
        body: JSON.stringify({
          text,
          speech: speechRequested,
          attachment_ids: submission.attachmentIds,
        }),
      });
      pending.current = null;
      setDraft("");
      setAttachments([]);
      setAttachConsent(false);
      scrollNearEnd.current = true;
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

  async function cancel(turn: string) {
    setVoiceCancel(value => value + 1);
    const hadPlayback = textPlayerRef.current?.stop() ?? false;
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

  async function handleInstallPwa() {
    if (!installPrompt) return;
    setInstalling(true);
    setInstallFeedback("");
    try {
      await installPrompt.prompt();
      const choice = await installPrompt.userChoice;
      setInstallFeedback(
        choice.outcome === "accepted"
          ? "앱 설치를 진행하고 있습니다."
          : "앱 설치가 취소되었습니다. 언제든 다시 설치할 수 있습니다.",
      );
      if (choice.outcome === "accepted") setInstallPrompt(null);
    } catch {
      setInstallFeedback("설치 프롬프트를 열 수 없습니다.");
    } finally {
      setInstalling(false);
    }
  }

  function handleApplySwUpdate() {
    const waiting = swRegistrationRef.current?.waiting;
    if (waiting) {
      waiting.postMessage({ type: "SKIP_WAITING" });
    }
    setSwUpdateAvailable(false);
    window.location.reload();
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

  const connected = connection === "연결됨";
  const transportLabel = activeTransport === "sse" ? "SSE" : activeTransport === "ws" ? "WS" : null;
  const connectionLabel = connected && transportLabel ? `정상 · ${transportLabel}` : connection;
  const replyStateTag: ReplyStateTag = !connected && connection !== "연결 중"
    ? "disconnected"
    : partial
      ? "partial"
      : latestTurn?.state === "cancelled"
        ? "cancelled"
        : latestTurn?.state === "failed"
          ? "failed"
          : reply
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

  const installInfo = detectInstallSupport(
    readCurrentInstallEnvironment(installPrompt !== null),
  );

  const titleSource = (latestTurn?.text ?? conversation?.persona_name ?? "대화")
    .replace(/\s+/g, " ")
    .trim();
  const chatTitle =
    titleSource.length > 30 ? `${titleSource.slice(0, 29)}…` : titleSource || "대화";
  const micCaption = voiceStatus.includes("녹음") ? "마이크 활성" : "마이크 꺼짐";
  const evidenceCount = (reply?.parts ?? []).filter((part) => part.type === "widget").length;
  const speechEnabledEffective = chatMode === "normal" && speechOutput;
  const attachmentPickerDisabled =
    !conversation ||
    sending ||
    attaching ||
    !attachConsent ||
    !canAttachMore(attachmentLimits, attachments.length);
  const attachmentInputRef = useRef<HTMLInputElement>(null);

  function scrollNearEndHandler(currentTarget: HTMLElement) {
    scrollNearEnd.current =
      currentTarget.scrollHeight - currentTarget.scrollTop - currentTarget.clientHeight < 120;
  }

  const chatMessages = (
    <>
      {!latestTurn && (
        <div className="empty-state">
          <h2>
            {authDenied
              ? "세션 인증이 필요합니다"
              : loadError
                ? "대화를 열 수 없어요"
                : conversation
                  ? "어떤 이야기를 나눌까요?"
                  : "대화를 불러오는 중"}
          </h2>
          {loadError && (
            <Button variant="secondary" size="sm" onClick={reconnect}>
              다시 연결
            </Button>
          )}
        </div>
      )}
      {latestTurn && (
        <div className="chat-message chat-message-user">
          <span className="chat-message-time">
            {new Date(latestTurn.created_at).toLocaleTimeString("ko-KR", {
              hour: "2-digit",
              minute: "2-digit",
            })}
          </span>
          <div className="chat-bubble chat-bubble-user">
            <section className="user-caption" aria-label="내 발화" tabIndex={0}>
              <MathText text={latestTurn.text} className="user-caption-text" />
            </section>
            {latestTurn.attachments && latestTurn.attachments.length > 0 && (
              <ul className="user-attachments" aria-label="내 첨부">
                {latestTurn.attachments.map((item) => {
                  const expiry = formatAttachmentExpiry(item.expires_at);
                  return (
                    <li key={item.id} className="attachment-chip">
                      <span>{item.filename ?? "첨부"}</span>
                      <span className="attachment-meta">
                        {ATTACHMENT_KIND_LABELS[item.kind]} · {formatAttachmentSize(item.size)} ·{" "}
                        {attachmentStatusLabel(item)}
                        {expiry ? ` · 만료 ${expiry}` : ""}
                      </span>
                      {item.status === "attached" && !item.expired && (
                        <a
                          className="attachment-download"
                          href={attachmentContentPath(item.id)}
                          download
                        >
                          내려받기
                        </a>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </div>
      )}
      <div className="chat-message chat-message-assistant">
        <CompanionAvatar name={conversation?.persona_name ?? "Main"} />
        <section className="agent-caption" aria-label="에이전트 응답">
          {inProgress && latestTurn && (
            <div className="progress">
              <span>{latestTurn.state === "queued" ? "응답 대기 중" : "응답 작성 중"}</span>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => void cancel(latestTurn.turn_id)}
                disabled={cancelling.includes(latestTurn.turn_id)}
              >
                {cancelling.includes(latestTurn.turn_id) ? "중지 요청 중" : "응답 중지"}
              </Button>
            </div>
          )}
          <div className="chat-bubble chat-bubble-assistant">
            {reply && (
              <MessageContent text={reply.text} parts={reply.parts} className="caption-text" />
            )}
            {partial && (
              <MessageContent
                text={partial}
                widgetParts={partialWidgetList}
                className="caption-text partial"
                partial
              />
            )}
            {latestTurn?.state === "failed" && (
              <p className="caption-text reply-error">
                응답을 작성하지 못했습니다. 다시 메시지를 보내 주세요.
              </p>
            )}
            {latestTurn?.state === "cancelled" && (
              <p className="caption-text reply-state">응답이 중지되었습니다.</p>
            )}
          </div>
          <div ref={end} />
        </section>
      </div>
    </>
  );

  const chatComposer = (
    <footer className="chat-composer">
      {notice && (
        <p className="notice" role="alert">
          {notice}
        </p>
      )}
      <form onSubmit={(event) => void send(event)}>
        <label htmlFor="draft" className="sr-only">
          메시지
        </label>
        <textarea
          id="draft"
          rows={1}
          maxLength={4000}
          placeholder="메시지를 입력하세요..."
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (
              event.key === "Enter" &&
              (event.ctrlKey || event.metaKey) &&
              !event.nativeEvent.isComposing
            ) {
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }
          }}
          disabled={!conversation || sending}
        />
        {attachments.length > 0 && (
          <ul className="attachment-list" aria-label="첨부 파일">
            {attachments.map((item) => (
              <li key={item.id} className="attachment-chip">
                <span>{item.filename ?? "첨부"}</span>
                <span className="attachment-meta">
                  {ATTACHMENT_KIND_LABELS[item.kind]} · {formatAttachmentSize(item.size)}
                </span>
                <button
                  type="button"
                  onClick={() => void removeAttachment(item.id)}
                  disabled={sending || attaching}
                  aria-label={`${item.filename ?? "첨부"} 제거`}
                >
                  제거
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="composer-toolbar">
          <div className="composer-caption">
            <span className="composer-mic-caption">
              {chatMode === "sfw" ? "SFW · 음성 비활성" : micCaption}
            </span>
            <span className="composer-retention-caption"> · 원문 {retentionDays}일 보관</span>
          </div>
          <div className="composer-actions">
            <label className="attachment-consent">
              <input
                type="checkbox"
                checked={attachConsent}
                disabled={attaching || !conversation}
                onChange={(event) => setAttachConsent(event.target.checked)}
              />
              첨부 동의
            </label>
            <input
              ref={attachmentInputRef}
              type="file"
              className="sr-only"
              multiple
              accept={attachmentAcceptValue(attachmentLimits)}
              disabled={attachmentPickerDisabled}
              onChange={(event) => {
                void attachFiles(event.target.files);
                event.target.value = "";
              }}
            />
            <Button
              variant="ghost"
              size="sm"
              icon={<PaperclipIcon />}
              disabled={attachmentPickerDisabled}
              onClick={() => attachmentInputRef.current?.click()}
            >
              첨부
            </Button>
            <Button
              variant="ghost"
              size="sm"
              icon={<ScreenShareIcon />}
              onClick={() => setNotice("화면 공유는 준비 중입니다.")}
            >
              화면 공유
            </Button>
            <VoiceControls
              disabled={!online || authDenied || !conversation || chatMode === "sfw"}
              cancelSignal={voiceCancel}
              speechEnabled={speechEnabledEffective}
              onSpeechEnabledChange={changeSpeechOutput}
              status={voiceStatus}
              onStatus={setVoiceStatus}
            />
            {attaching && (
              <span className="attachment-meta" role="status">
                첨부 확인 중
              </span>
            )}
            <Button
              type="submit"
              variant="primary"
              size="sm"
              disabled={!conversation || sending || attaching || !draft.trim()}
            >
              {sending ? "보내는 중" : "전송"}
            </Button>
          </div>
        </div>
      </form>
    </footer>
  );

  const activeMainNav =
    route.kind === "companion" || route.kind === "conversation"
      ? "chat"
      : mainNavIdForRoute(route);

  return (
    <div className="pda-layout" data-route={route.kind} data-chat-mode={chatMode}>
      <a href="#main-content" className="skip-link">
        본문으로 건너뛰기
      </a>

      <AppSidebar
        active={activeMainNav}
        collapsed={sidebarCollapsed}
        onToggleCollapse={toggleSidebar}
        onNavigate={navigateTo}
        connectionLabel={connectionLabel}
        connected={connected}
        pwaOpen={pwaPanelOpen}
        onOpenPwa={() => setPwaPanelOpen(true)}
      />

      <main
        id="main-content"
        className={`companion${route.kind !== "companion" ? " companion-history" : ""}`}
        data-async-state={companionAsyncState}
        data-reply-state={replyStateTag}
      >
        {route.kind === "memories" ? (
          <MemoryView />
        ) : route.kind === "inbox" || route.kind === "notification" ? (
          <InboxView
            notificationId={
              route.kind === "notification" ? route.notificationId : undefined
            }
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
            {ephemeral?.active && (
              <section className="ephemeral-bar" data-active="true" aria-label="임시 대화">
                <Badge tone="info">
                  임시 대화 · 저장·학습 안 함 · TTL{" "}
                  {Math.max(1, Math.round(ephemeral.ttl_seconds / 60))}분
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
                    ? "제한 모드(Degraded): LLM 응답 슬롯이 불명확한 상태로 보류 중입니다. Provider 설정에서 슬롯 상태를 확인하고 운영자 해제해 주세요."
                    : "제한 모드(Degraded): 워커 상태가 지연 중입니다. 기존 이력 조회는 가능합니다."}
                </span>
                {slotBlocked && (
                  <Button size="sm" onClick={() => navigateTo("/settings/providers")}>
                    Provider 설정
                  </Button>
                )}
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

            <div className="chat-workspace" data-mode={chatMode}>
              <section className="companion-stage" aria-label="캐릭터 스테이지">
                <AvatarStage
                  character={conversation?.character}
                  motionState={avatarMotion}
                  expressionPlan={emotion?.expression ?? null}
                  expressionIntensity={expressionIntensity}
                  voiceAvailable={voiceAvailable && chatMode === "normal"}
                  personaName={conversation?.persona_name ?? "Main"}
                />
              </section>
              <div className="chat-pane">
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
                    {chatMessages}
                  </section>
                  <aside className="widget-rail" aria-label="위젯">
                    <WidgetScreen parts={reply?.parts} />
                  </aside>
                </div>
                {chatComposer}
              </div>
            </div>
          </>
        )}
      </main>

      <MobileTabBar
        active={mobileTabIdForRoute(route, pathname)}
        onNavigate={navigateTo}
        connectionLabel={connectionLabel}
        connected={connected}
      />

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
        connectionLabel={connection}
        activeTransport={activeTransport}
        transportPreference={transportPreference}
        onTransportChange={(next) => {
          setTransportPreference(next);
          setAttempt((previous) => previous + 1);
        }}
        lastEventSeq={lastEventSeq}
        backendMode={backendMode}
        onResync={reconnect}
      />
    </div>
  );
}
