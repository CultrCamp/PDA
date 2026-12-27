import { resolveCharacterAvatarModel } from "./avatarPreferences";
import type { Conversation, Message, WidgetPart } from "./chat";
import { replyFailureMessage } from "./chatTurn.ts";
import { MathText } from "./MathRenderer";
import { MessageContent } from "./MessageContent";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { formatTimeInZone } from "./serverTimezoneFormat";
import { AttachmentChip } from "./ui/AttachmentChip";
import { Button, CompanionAvatar } from "./ui/primitives";

export interface ChatMessagesProps {
  readonly latestTurn: Message | undefined;
  readonly reply: Message | undefined;
  readonly partial: string | undefined;
  readonly partialWidgetList: WidgetPart[] | undefined;
  readonly inProgress: boolean;
  readonly cancelling: readonly string[];
  readonly onCancel: (turnId: string) => void;
  readonly authDenied: boolean;
  readonly loadError: boolean;
  readonly conversation: Conversation | undefined;
  readonly onReconnect: () => void;
}

/** Latest user turn and assistant reply rendered as ChatMessage bubbles. */
export function ChatMessages({
  latestTurn,
  reply,
  partial,
  partialWidgetList,
  inProgress,
  cancelling,
  onCancel,
  authDenied,
  loadError,
  conversation,
  onReconnect,
}: ChatMessagesProps) {
  const timeZone = useDisplayTimezone();
  const avatarUrl = conversation?.character
    ? resolveCharacterAvatarModel(conversation.character).avatarUrl
    : undefined;
  return (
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
            <Button variant="secondary" size="sm" onClick={onReconnect}>
              다시 연결
            </Button>
          )}
        </div>
      )}
      {latestTurn && (
        <div className="chat-message chat-message-user">
          <span className="chat-message-time">
            {formatTimeInZone(latestTurn.created_at, timeZone)}
          </span>
          <div className="chat-bubble chat-bubble-user">
            <section className="user-caption" aria-label="내 발화" tabIndex={0}>
              <MathText text={latestTurn.text} className="user-caption-text" />
            </section>
            {latestTurn.attachments && latestTurn.attachments.length > 0 && (
              <ul className="user-attachments" aria-label="내 첨부">
                {latestTurn.attachments.map((item) => (
                  <AttachmentChip key={item.id} attachment={item} />
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
      <div className="chat-message chat-message-assistant">
        <CompanionAvatar name={conversation?.persona_name ?? "Main"} src={avatarUrl} />
        <section className="agent-caption" aria-label="에이전트 응답">
          {inProgress && latestTurn && (
            <div className="progress">
              <span>{latestTurn.state === "queued" ? "응답 대기 중" : "응답 작성 중"}</span>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onCancel(latestTurn.turn_id)}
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
                {replyFailureMessage(latestTurn.error_code)}
              </p>
            )}
            {latestTurn?.state === "cancelled" && (
              <p className="caption-text reply-state">응답이 중지되었습니다.</p>
            )}
          </div>
        </section>
      </div>
    </>
  );
}
