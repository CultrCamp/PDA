import { PushSubscriptionsSection } from "./PushSubscriptionsSection";

export function NotificationSettings() {
  return (
    <div className="settings-grid">
      <section
        className="ui-card settings-card"
        aria-labelledby="notification-settings-heading"
      >
        <h2 id="notification-settings-heading">알림 및 Web Push</h2>
        <PushSubscriptionsSection />
      </section>
    </div>
  );
}
