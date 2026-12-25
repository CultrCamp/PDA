import { VoiceControls } from "./VoiceControls";
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, MouseEvent } from "react";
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
import { navigateTo, notifyAuthDenied, parseAppRoute, usePathname } from "./navigation";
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

type ReplyStateTag = "idle" | "partial" | "final" | "cancelled" | "failed" | "disconnected";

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
      trackerRef.current.reset();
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
        const missed = await readEventsSince(trackerRef.current.lastSeq, controller.signal);
        if (controller.signal.aborted || missed.length === 0) return;
        let sawLifecycle = false;
        for (const event of missed) {
          const result = trackerRef.current.apply(event);
          if (!result.applied) continue;
          if (result.terminal) {
            sawLifecycle = true;
            setCancelling((previous) => previous.filter((turn) => turn !== result.streamId));
          } else if (event.type !== "chat.delta" && event.type !== "chat.voice") {
            sawLifecycle = true;
          }
        }
        setLastEventSeq(trackerRef.current.lastSeq);
        setPartials(trackerRef.current.partials);
        setPartialWidgets(trackerRef.current.parts);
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
          getAfterSeq: () => trackerRef.current.lastSeq,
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
            const result = trackerRef.current.apply(event);
            if (!result.applied) return;
            setLastEventSeq(trackerRef.current.lastSeq);
            setPartials(trackerRef.current.partials);
            setPartialWidgets(trackerRef.current.parts);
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
    trackerRef.current.reset();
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
    if (speechOutputRef.current) player.prepare();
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
          speech: speechOutputRef.current,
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

  function handleNavClick(path: string) {
    return (event: MouseEvent<HTMLAnchorElement>) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      navigateTo(path);
    };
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

  const navLinks = (
    <nav className="app-nav" aria-label="주 메뉴">
      <a
        href="/app/history"
        className="nav-item nav-history"
        aria-current={route.kind === "history" || route.kind === "conversation" ? "page" : undefined}
        onClick={handleNavClick("/app/history")}
      >
        이력
      </a>
      <a
        href="/app/memories"
        className="nav-item nav-memories"
        aria-current={route.kind === "memories" ? "page" : undefined}
        onClick={handleNavClick("/app/memories")}
      >
        기억
      </a>
      <a
        href="/app/knowledge"
        className="nav-item nav-knowledge"
        aria-current={route.kind === "knowledge" ? "page" : undefined}
        onClick={handleNavClick("/app/knowledge")}
      >
        지식
      </a>
      <a
        href="/app/inbox"
        className="nav-item nav-inbox"
        aria-current={
          route.kind === "inbox" || route.kind === "notification" ? "page" : undefined
        }
        onClick={handleNavClick("/app/inbox")}
      >
        인박스
      </a>
      <a
        href="/app"
        className="nav-item nav-chat"
        aria-current={route.kind === "companion" ? "page" : undefined}
        onClick={handleNavClick("/app")}
      >
        대화
      </a>
      <button
        type="button"
        className="nav-item nav-pwa"
        aria-haspopup="dialog"
        aria-expanded={pwaPanelOpen}
        onClick={() => setPwaPanelOpen(true)}
      >
        앱·연결
      </button>
      <span className="connection nav-connection" data-connected={connected} role="status">
        {connection}
      </span>
    </nav>
  );

  return (
    <div className="pda-layout" data-route={route.kind}>
      <a href="#main-content" className="skip-link">
        본문으로 건너뛰기
      </a>

      {navLinks}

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
        ) : (
          <>
            {(backendMode === "degraded" || slotBlocked !== null) && (
              <div className="state-banner state-banner-degraded" role="alert">
                <span>
                  {slotBlocked
                    ? "제한 모드(Degraded): LLM 응답 슬롯이 불명확한 상태로 보류 중입니다. Provider 설정에서 슬롯 상태를 확인하고 운영자 해제해 주세요."
                    : "제한 모드(Degraded): 워커 상태가 지연 중입니다. 기존 이력 조회는 가능합니다."}
                </span>
                {slotBlocked && (
                  <button
                    type="button"
                    className="chip chip-sm"
                    onClick={() => navigateTo("/settings/providers")}
                  >
                    Provider 설정
                  </button>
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
                <button type="button" className="chip chip-sm" onClick={reconnect}>
                  다시 연결
                </button>
              </div>
            )}

            <section
              className="ephemeral-bar"
              data-active={ephemeral?.active ? "true" : "false"}
              aria-label="임시 대화"
            >
              <button
                type="button"
                className="chip chip-sm"
                disabled={ephemeralBusy || !online || authDenied || !conversation}
                onClick={() => void toggleEphemeral(!ephemeral?.active)}
              >
                {ephemeral?.active ? "임시 대화 종료" : "임시 대화 시작"}
              </button>
              {ephemeral?.active && (
                <>
                  <span className="badge badge-ephemeral" role="status">
                    임시 대화 · 저장·학습 안 함 · TTL {Math.max(1, Math.round(ephemeral.ttl_seconds / 60))}분
                  </span>
                  <label className="ephemeral-recall">
                    <input
                      type="checkbox"
                      checked={ephemeral.recall_existing_memories}
                      disabled={ephemeralBusy}
                      onChange={(event) => void toggleEphemeralRecall(event.target.checked)}
                    />
                    기존 기억 조회
                  </label>
                </>
              )}
            </section>

            <div className="companion-workspace">
              <AvatarStage character={conversation?.character} overlayControls={
                <VoiceControls
                  disabled={!online || authDenied || !conversation}
                  cancelSignal={voiceCancel}
                  speechEnabled={speechOutput}
                  onSpeechEnabledChange={changeSpeechOutput}
                  status={voiceStatus}
                  onStatus={setVoiceStatus}
                />
              }
                motionState={avatarMotion}
                expressionPlan={emotion?.expression ?? null}
                expressionIntensity={expressionIntensity}
                voiceAvailable={voiceAvailable}
                personaName={conversation?.persona_name ?? "Main"}
                captionAbove={
                  <section className="agent-caption" aria-label="에이전트 응답">
                    {inProgress && latestTurn && (
                      <div className="progress">
                        <span>{latestTurn.state === "queued" ? "응답 대기 중" : "응답 작성 중"}</span>
                        <button
                          type="button"
                          onClick={() => void cancel(latestTurn.turn_id)}
                          disabled={cancelling.includes(latestTurn.turn_id)}
                        >
                          {cancelling.includes(latestTurn.turn_id) ? "중지 요청 중" : "응답 중지"}
                        </button>
                      </div>
                    )}
                    <div
                      className="caption-content"
                      tabIndex={0}
                      aria-label="응답 내용"
                      onScroll={({ currentTarget }) => {
                        scrollNearEnd.current =
                          currentTarget.scrollHeight -
                            currentTarget.scrollTop -
                            currentTarget.clientHeight <
                          120;
                      }}
                    >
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
                          {loadError && <button type="button" onClick={reconnect}>다시 연결</button>}
                        </div>
                      )}
                      {reply && (
                        <MessageContent
                          text={reply.text}
                          parts={reply.parts}
                          className="caption-text"
                        />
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
                      <div ref={end} />
                    </div>
                  </section>
                }
                captionBelow={
                  <div className="dialogue-bottom">
                    {latestTurn && (
                      <>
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
                                    {ATTACHMENT_KIND_LABELS[item.kind]} ·{" "}
                                    {formatAttachmentSize(item.size)} ·{" "}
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
                      </>
                    )}
                    <footer className="composer">
                      {notice && (
                        <p className="notice" role="alert">
                          {notice}
                        </p>
                      )}

                      <form onSubmit={(event) => void send(event)}>
                        <label htmlFor="draft">메시지</label>
                        <div className="compose-row">
                          <textarea
                            id="draft"
                            rows={1}
                            maxLength={4000}
                            placeholder="Main에게 메시지 보내기 (Ctrl+Enter 전송)"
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
                          <button
                            type="submit"
                            disabled={!conversation || sending || attaching || !draft.trim()}
                          >
                            {sending ? "보내는 중" : "보내기"}
                          </button>
                        </div>
                        <div className="attachment-bar">
                          <label className="attachment-consent">
                            <input
                              type="checkbox"
                              checked={attachConsent}
                              disabled={attaching || !conversation}
                              onChange={(event) => setAttachConsent(event.target.checked)}
                            />
                            첨부 분석·전송 동의
                          </label>
                          <label className="attachment-pick">
                            첨부
                            <input
                              type="file"
                              multiple
                              accept={attachmentAcceptValue(attachmentLimits)}
                              disabled={
                                !conversation ||
                                sending ||
                                attaching ||
                                !attachConsent ||
                                !canAttachMore(attachmentLimits, attachments.length)
                              }
                              onChange={(event) => {
                                void attachFiles(event.target.files);
                                event.target.value = "";
                              }}
                            />
                          </label>
                          {attaching && (
                            <span className="attachment-meta" role="status">
                              첨부 확인 중
                            </span>
                          )}
                        </div>
                        {attachments.length > 0 && (
                          <ul className="attachment-list" aria-label="첨부 파일">
                            {attachments.map((item) => (
                              <li key={item.id} className="attachment-chip">
                                <span>{item.filename ?? "첨부"}</span>
                                <span className="attachment-meta">
                                  {ATTACHMENT_KIND_LABELS[item.kind]} ·{" "}
                                  {formatAttachmentSize(item.size)}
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
                      </form>
                    </footer>
                  </div>
                }
              />
              <WidgetScreen parts={reply?.parts} />
            </div>
          </>
        )}
      </main>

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
