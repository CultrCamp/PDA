import { resolveCharacterAvatarModel } from "./avatarPreferences";
import type { Conversation, Message } from "./chat";
import { replyFailureMessage } from "./chatTurn.ts";
import { MarkdownText } from "./MarkdownText";
import { MessageContent } from "./MessageContent";
import { useDisplayTimezone } from "./ServerTimezoneContext";
import { formatTimeInZone } from "./serverTimezoneFormat";
import { AttachmentChip } from "./ui/AttachmentChip";
import { Button, CompanionAvatar } from "./ui/primitives";
import { useI18n } from "./i18n/store.ts";

export interface ChatMessagesProps {
  readonly latestTurn: Message | undefined;
  readonly reply: Message | undefined;
  readonly partial: string | undefined;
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
  inProgress,
  cancelling,
  onCancel,
  authDenied,
  loadError,
  conversation,
  onReconnect,
}: ChatMessagesProps) {
  const { t } = useI18n();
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
              ? t("chat.messages.empty.auth")
              : loadError
                ? t("chat.messages.empty.loadError")
                : conversation
                  ? t("chat.messages.empty.ready")
                  : t("chat.messages.empty.loading")}
          </h2>
          {loadError && (
            <Button variant="secondary" size="sm" onClick={onReconnect}>
              {t("chat.messages.reconnect")}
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
            <section
              className="user-caption"
              aria-label={t("chat.messages.userCaption")}
              tabIndex={0}
            >
              <MarkdownText text={latestTurn.text} className="user-caption-text" />
            </section>
            {latestTurn.attachments && latestTurn.attachments.length > 0 && (
              <ul className="user-attachments" aria-label={t("chat.messages.userAttachments")}>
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
        <section className="agent-caption" aria-label={t("chat.messages.agentCaption")}>
          {inProgress && latestTurn && (
            <div className="progress">
              <span>
                {latestTurn.state === "queued"
                  ? t("chat.messages.waiting")
                  : t("chat.messages.writing")}
              </span>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => onCancel(latestTurn.turn_id)}
                disabled={cancelling.includes(latestTurn.turn_id)}
              >
                {cancelling.includes(latestTurn.turn_id)
                  ? t("chat.messages.cancelRequesting")
                  : t("chat.messages.cancelReply")}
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
              <p className="caption-text reply-state">{t("chat.messages.cancelled")}</p>
            )}
          </div>
        </section>
      </div>
    </>
  );
}
