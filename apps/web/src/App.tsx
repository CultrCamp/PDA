import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { AvatarMotionState } from "@pda/live2d-adapter";
import { AvatarStage } from "./AvatarStage";
import { chatRequest, ChatRequestError, readMessages } from "./chat";
import type { ChatEvent, Conversation, Message } from "./chat";
import { useAutoHideChrome } from "./useAutoHideChrome";

export function App() {
  const topChrome = useAutoHideChrome("top");
  const [conversation, setConversation] = useState<Conversation>();
  const [messages, setMessages] = useState<Message[]>([]);
  const [partials, setPartials] = useState<Record<string, string>>({});
  const [connection, setConnection] = useState("연결 중");
  const [notice, setNotice] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [cancelling, setCancelling] = useState<string[]>([]);
  const [loadError, setLoadError] = useState(false);
  const [mockLoginAvailable, setMockLoginAvailable] = useState(false);
  const [signingIn, setSigningIn] = useState(false);
  const [chatHidden, setChatHidden] = useState(false);
  const pending = useRef<{ text: string; key: string } | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const scrollNearEnd = useRef(true);
  const retryDelay = useRef(1000);

  useEffect(() => {
    const controller = new AbortController();
    let source: EventSource | undefined;
    let refreshTimer: ReturnType<typeof setTimeout>;
    let reconnectTimer: ReturnType<typeof setTimeout>;
    let generation = 0;
    const scheduleReconnect = () => {
      clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(() => {
        setNotice("");
        setAttempt((previous) => previous + 1);
      }, retryDelay.current);
      retryDelay.current = Math.min(retryDelay.current * 2, 8000);
    };
    const refresh = () => {
      clearTimeout(refreshTimer);
      const current = ++generation;
      refreshTimer = setTimeout(() => {
        void readMessages(controller.signal).then(
          (items) => {
            if (!controller.signal.aborted && current === generation) setMessages(items);
          },
          () => {
            if (!controller.signal.aborted) setNotice("대화 이력을 불러올 수 없습니다.");
          },
        );
      }, 100);
    };

    void chatRequest<Conversation>("/conversations/active", { signal: controller.signal })
      .then((active) => {
        if (controller.signal.aborted) return;
        setConversation(active);
        setLoadError(false);
        refresh();
        source = new EventSource("/api/v1/events/stream");
        source.onopen = () => {
          retryDelay.current = 1000;
          setConnection("연결됨");
          refresh();
        };
        source.onerror = () => {
          setConnection("다시 연결 중");
          if (source?.readyState === EventSource.CLOSED) {
            setConversation(undefined);
            setPartials({});
            scheduleReconnect();
          }
        };
        source.onmessage = ({ data }) => {
          const event = JSON.parse(data) as ChatEvent;
          const id = event.stream_id;
          if (event.type === "chat.delta") {
            setPartials((previous) => ({ ...previous, [id]: (previous[id] ?? "") + (event.payload.text ?? "") }));
            return;
          }
          if (event.type === "chat.completed" || event.type === "chat.cancelled" || event.type === "chat.failed") {
            setPartials((previous) => {
              const next = { ...previous };
              delete next[id];
              return next;
            });
            setCancelling((previous) => previous.filter((turn) => turn !== id));
          }
          refresh();
        };
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const authRequired = error instanceof ChatRequestError && error.status === 401;
        setConversation(undefined);
        if (authRequired) {
          setMessages([]);
          setPartials({});
        }
        setLoadError(true);
        setMockLoginAvailable(error instanceof ChatRequestError && error.mockLoginAvailable);
        setConnection(authRequired ? "인증 필요" : "연결 끊김");
        setNotice(error instanceof ChatRequestError ? error.message : "대화 서비스에 연결할 수 없습니다.");
        if (!authRequired && attempt > 0) scheduleReconnect();
      });

    return () => {
      controller.abort();
      source?.close();
      clearTimeout(refreshTimer);
      clearTimeout(reconnectTimer);
    };
  }, [attempt]);

  useEffect(() => {
    if (!chatHidden && scrollNearEnd.current) end.current?.scrollIntoView({ block: "end" });
  }, [messages, partials, chatHidden]);

  function reconnect() {
    retryDelay.current = 1000;
    setNotice("");
    setLoadError(false);
    setConnection("연결 중");
    setAttempt((previous) => previous + 1);
  }

  async function mockLogin() {
    setSigningIn(true);
    setNotice("");
    try {
      await chatRequest("/mock-login", { method: "POST" });
      setMockLoginAvailable(false);
      reconnect();
    } catch (error) {
      setNotice(error instanceof ChatRequestError ? error.message : "Mock 로그인에 실패했습니다.");
    } finally {
      setSigningIn(false);
    }
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || sending || !conversation) return;
    const submission = pending.current?.text === text
      ? pending.current
      : { text, key: crypto.randomUUID() };
    pending.current = submission;
    setSending(true);
    setNotice("");
    try {
      await chatRequest("/turns", {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": submission.key },
        body: JSON.stringify({ text }),
      });
      pending.current = null;
      setDraft("");
      scrollNearEnd.current = true;
    } catch (error) {
      setNotice(error instanceof ChatRequestError ? error.message : "전송 결과를 확인할 수 없습니다. 다시 보내 주세요.");
    } finally {
      setSending(false);
    }
  }

  async function cancel(turn: string) {
    setCancelling((previous) => [...previous, turn]);
    try {
      const result = await chatRequest<{ state: string }>(`/turns/${turn}/cancellation`, { method: "PUT" });
      if (result.state !== "running") setCancelling((previous) => previous.filter((id) => id !== turn));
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
  const avatarMotion: AvatarMotionState =
    Object.keys(partials).length > 0 || turns.some((turn) => turn.state === "running")
      ? "speaking"
      : turns.some((turn) => turn.state === "queued")
        ? "thinking"
        : latestTurn?.state === "failed"
          ? "error"
          : "idle";

  return (
    <main className="companion">
      <div
        className="chrome-collapse"
        data-chrome="top"
        data-shown={topChrome.shown}
        ref={topChrome.wrapperRef}
      >
        <header className="app-header" ref={topChrome.contentRef}>
          <span className="brand-mark" aria-hidden="true">M</span>
          <div className="app-title">
            <span>AI Companion</span>
            <h1>{conversation?.persona_name ?? "Main"}</h1>
          </div>
          <button
            type="button"
            className="chat-toggle"
            aria-expanded={!chatHidden}
            aria-controls="caption-above caption-below"
            onClick={() => setChatHidden((previous) => !previous)}
          >
            {chatHidden ? "대화 보기" : "대화 숨기기"}
          </button>
          <span className="connection" data-connected={connection === "연결됨"} role="status">
            {connection}
          </span>
        </header>
      </div>

      <div className="companion-workspace">
        <AvatarStage
          motionState={avatarMotion}
          personaName={conversation?.persona_name ?? "Main"}
          captionsHidden={chatHidden}
          captionAbove={
            <section className="agent-caption" aria-label="에이전트 응답">
              {inProgress && latestTurn && (
                <div className="progress">
                  <span>{latestTurn.state === "queued" ? "응답 대기 중" : "응답 작성 중"}</span>
                  <button onClick={() => void cancel(latestTurn.turn_id)} disabled={cancelling.includes(latestTurn.turn_id)}>
                    {cancelling.includes(latestTurn.turn_id) ? "중지 요청 중" : "응답 중지"}
                  </button>
                </div>
              )}
              <div className="caption-content" tabIndex={0} aria-label="응답 내용"
                onScroll={({ currentTarget }) => {
                  scrollNearEnd.current = currentTarget.scrollHeight - currentTarget.scrollTop - currentTarget.clientHeight < 120;
                }}
              >
                {!latestTurn && (
                  <div className="empty-state">
                    <h2>{loadError ? "대화를 열 수 없어요" : conversation ? "어떤 이야기를 나눌까요?" : "대화를 불러오는 중"}</h2>
                    {loadError && (mockLoginAvailable ? (
                      <button onClick={() => void mockLogin()} disabled={signingIn}>
                        {signingIn ? "로그인 중" : "Mock 로그인"}
                      </button>
                    ) : <button onClick={reconnect}>다시 연결</button>)}
                  </div>
                )}
                {reply && <p className="caption-text">{reply.text}</p>}
                {partial && <p className="caption-text partial">{partial}</p>}
                {latestTurn?.state === "failed" && <p className="caption-text reply-error">응답을 작성하지 못했습니다. 다시 메시지를 보내 주세요.</p>}
                {latestTurn?.state === "cancelled" && <p className="caption-text reply-state">응답이 중지되었습니다.</p>}
                <div ref={end} />
              </div>
            </section>
          }
          captionBelow={
            <div className="dialogue-bottom">
              {latestTurn && (
                <section className="user-caption" aria-label="내 발화" tabIndex={0}>
                  <p>{latestTurn.text}</p>
                </section>
              )}
              <footer className="composer">
                {conversation?.mock_preview && (
                  <p className="preview-note">로컬 Mock 검수 · 서버가 다시 로드되면 대화가 삭제됩니다.</p>
                )}
                {notice && <p className="notice" role="alert">{notice}</p>}
                <form onSubmit={(event) => void send(event)}>
                  <label htmlFor="draft">메시지</label>
                  <div className="compose-row">
                    <textarea
                      id="draft" rows={1} maxLength={4000} placeholder="Main에게 메시지 보내기 (Ctrl+Enter 전송)"
                      value={draft} onChange={(event) => setDraft(event.target.value)}
                      onKeyDown={(event) => {
                        if (
                          event.key === "Enter"
                          && (event.ctrlKey || event.metaKey)
                          && !event.nativeEvent.isComposing
                        ) {
                          event.preventDefault();
                          event.currentTarget.form?.requestSubmit();
                        }
                      }}
                      disabled={!conversation || sending}
                    />
                    <button type="submit" disabled={!conversation || sending || !draft.trim()}>
                      {sending ? "보내는 중" : "보내기"}
                    </button>
                  </div>
                </form>
              </footer>
            </div>
          }
        />
      </div>
    </main>
  );
}
