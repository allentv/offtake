import { useState, type ReactNode } from "react";
import { apiPost } from "../../../app/api";
import { ErrorNotice } from "../../../app/ErrorNotice";
import { useApi } from "../../../app/useApi";

/** Presence booleans only — the API never sends a secret, so none reaches this screen. */
interface ChannelsResponse {
  slack: boolean;
  email: boolean;
}

interface TestResponse {
  sent: Record<string, boolean>;
  failed: Record<string, string>;
}

interface Channel {
  key: keyof ChannelsResponse;
  label: string;
  env: string;
}

const CHANNELS: Channel[] = [
  { key: "slack", label: "Slack webhook", env: "OFFTAKE_SLACK_WEBHOOK_URL" },
  { key: "email", label: "SMTP email", env: "AIRFLOW__SMTP__SMTP_HOST" },
];

const WHAT_FIRES = [
  "Failed runs notify on the final attempt — retries never alert.",
  "Freshness breaches notify at warn level as a warning and at error level as a failure.",
  "Control-plane health alerts — readiness, store, audit, approval age, and develop timeouts — notify through these channels too.",
];


function ChannelChip({ configured }: { configured: boolean }) {
  const style = configured
    ? "bg-green-100 text-green-700 ring-green-300"
    : "bg-amber-100 text-amber-700 ring-amber-300";
  return (
    <span
      className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${style}`}
    >
      {configured ? "Configured" : "Not configured"}
    </span>
  );
}

/**
 * Notification settings (add-notification-settings): per-channel presence,
 * an explicit banner when nothing would notify, the run-alerting contract
 * in plain words, and a test send whose per-channel outcome is the point —
 * success and failure both surface (design D2/D4).
 */
export default function NotificationsScreen() {
  const { data, error, loading, reload } = useApi<ChannelsResponse>("/api/alerts/channels");
  const [sending, setSending] = useState(false);
  const [result, setResult] = useState<TestResponse | null>(null);
  const [sendError, setSendError] = useState<string | null>(null);

  const unconfigured = data !== null && !data.slack && !data.email;

  const sendTest = async () => {
    if (sending) return;
    setSending(true);
    setSendError(null);
    setResult(null);
    try {
      setResult(await apiPost<TestResponse>("/api/alerts/test"));
    } catch (caught: unknown) {
      setSendError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setSending(false);
    }
  };

  let content: ReactNode;
  if (error) {
    content = <ErrorNotice message={error} onRetry={reload} />;
  } else if (loading && !data) {
    content = <p className="text-sm text-muted">Loading notification settings…</p>;
  } else {
    content = (
      <>
        {unconfigured ? (
          <div
            role="status"
            className="rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-800"
          >
            No notification channel is configured — failed runs will be silent until a channel is
            configured. Control-plane health alerts will be silent too.
          </div>
        ) : null}

        <section aria-labelledby="channels-heading" className="space-y-2">
          <h2 id="channels-heading" className="text-sm font-semibold">
            Channels
          </h2>
          <ul className="divide-y divide-border rounded-lg border border-border">
            {CHANNELS.map((channel) => (
              <li
                key={channel.key}
                className="flex items-center justify-between gap-4 px-4 py-2.5 text-sm"
              >
                <span>
                  <span className="font-medium">{channel.label}</span>
                  <span className="ml-2 text-xs text-muted">{channel.env}</span>
                </span>
                <ChannelChip configured={data?.[channel.key] ?? false} />
              </li>
            ))}
          </ul>
        </section>

        <section aria-labelledby="what-fires-heading" className="space-y-2">
          <h2 id="what-fires-heading" className="text-sm font-semibold">
            What fires
          </h2>
          <ul className="list-disc space-y-1 pl-5 text-sm text-muted">
            {WHAT_FIRES.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </section>

        <section aria-labelledby="test-heading" className="space-y-2">
          <h2 id="test-heading" className="text-sm font-semibold">
            Send a test
          </h2>
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => void sendTest()}
              disabled={sending || unconfigured}
              className="rounded border border-border bg-surface px-3 py-1.5 text-sm font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-50"
            >
              {sending ? "Sending…" : "Send test notification"}
            </button>
            {unconfigured ? (
              <span className="text-xs text-muted">
                Configure a channel above to enable the test.
              </span>
            ) : null}
          </div>
          {sendError !== null ? (
            <ErrorNotice
              title="Couldn’t send test:"
              message={sendError}
              onRetry={() => void sendTest()}
            />
          ) : null}
          {result ? (
            <ul className="space-y-1 text-sm">
              {CHANNELS.filter(
                (channel) => channel.key in result.sent || channel.key in result.failed,
              ).map((channel) => {
                const failure = result.failed[channel.key];
                return (
                  <li key={channel.key} className="flex items-center gap-2">
                    <span className="font-medium">{channel.label}:</span>
                    {failure ? (
                      <span className="text-red-700">failed — {failure}</span>
                    ) : (
                      <span className="text-green-700">delivered</span>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : null}
        </section>
      </>
    );
  }

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Notification settings</h1>
      {content}
    </div>
  );
}