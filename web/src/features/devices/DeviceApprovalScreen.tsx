/**
 * Device-approval page (add-dev-proxy task 4.3, design D1): the browser
 * half of `offtake dev login`. The route lives outside the app shell
 * behind the session guard (see features/devices/routes.tsx); this screen
 * loads the pending request, shows label + key fingerprint, and creates
 * the grant only on an explicit Approve from the signed-in identity.
 */

import { useEffect, useState, type ReactNode } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, apiPost } from "../../app/api";
import { ErrorNotice } from "../../app/ErrorNotice";
import { useApi } from "../../app/useApi";

type Decision = "approve" | "deny";
type RequestStatus = "pending" | "approved" | "denied" | "expired";

interface DeviceRequest {
  request_id: string;
  status: RequestStatus;
  device_id: string;
  label: string;
  fingerprint: string;
  /** Present once the request is approved — the bound identity. */
  subject?: string;
}

interface DecisionResult {
  status: "approved" | "denied";
  device_id?: string;
  subject?: string;
}

export default function DeviceApprovalScreen() {
  const [searchParams] = useSearchParams();
  const location = useLocation();
  const navigate = useNavigate();

  const requestId = searchParams.get("request_id");
  const { data, error, errorStatus, loading, reload } = useApi<DeviceRequest>(
    `/api/auth/device-requests/${encodeURIComponent(requestId ?? "")}`,
  );
  const [decision, setDecision] = useState<DecisionResult | null>(null);
  const [busy, setBusy] = useState<Decision | null>(null);
  const [failure, setFailure] = useState<{ action: Decision; message: string } | null>(null);

  // Same URL shape the guard loader builds in app/session.ts: back through
  // /login with this page (request_id included) as `next`.
  const loginHref = `/login?next=${encodeURIComponent(location.pathname + location.search)}`;

  // Session died while this page was open (the guard only covers entry).
  useEffect(() => {
    if (errorStatus === 401) navigate(loginHref);
  }, [errorStatus, loginHref, navigate]);

  async function decide(action: Decision): Promise<void> {
    if (busy !== null) return;
    setBusy(action);
    setFailure(null);
    try {
      const result = await apiPost<DecisionResult>(
        `/api/auth/device-requests/${encodeURIComponent(requestId ?? "")}/${action}`,
      );
      setDecision(result);
    } catch (caught: unknown) {
      if (caught instanceof ApiError && caught.status === 401) {
        navigate(loginHref);
        return;
      }
      setFailure({
        action,
        message: caught instanceof Error ? caught.message : String(caught),
      });
    } finally {
      setBusy(null);
    }
  }

  let content: ReactNode;
  if (errorStatus === 401) {
    content = <p className="mt-4 text-sm text-muted">Redirecting to sign-in…</p>;
  } else if (error !== null) {
    content = (
      <div className="mt-4">
        <ErrorNotice title="Couldn’t load device request:" message={error} onRetry={reload} />
      </div>
    );
  } else if (data === null) {
    content = <p className="mt-4 text-sm text-muted">Loading…</p>;
  } else {
    const status = decision?.status ?? data.status;
    const subject = decision?.subject ?? data.subject;
    if (status === "pending") {
      content = (
        <>
          <dl className="mt-4 space-y-3 text-sm">
            <div>
              <dt className="font-medium">Device</dt>
              <dd className="text-muted">{data.label}</dd>
            </div>
            <div>
              <dt className="font-medium">Key fingerprint</dt>
              <dd>
                <code
                  className="mt-1 block max-w-full select-all overflow-hidden text-ellipsis whitespace-nowrap rounded border border-border bg-surface-alt px-2 py-1 text-xs"
                  title={data.fingerprint}
                  aria-label={`Key fingerprint ${data.fingerprint}`}
                >
                  {data.fingerprint}
                </code>
              </dd>
            </div>
          </dl>
          <p className="mt-3 text-sm text-muted">
            Approving lets this device’s CLI act as your identity against the stack; the grant
            stays revocable.
          </p>
          {failure !== null ? (
            <div className="mt-3">
              <ErrorNotice
                title={`Couldn’t ${failure.action} this device:`}
                message={failure.message}
                onRetry={() => void decide(failure.action)}
              />
            </div>
          ) : null}
          <div className="mt-4 flex gap-2">
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void decide("approve")}
              className="rounded bg-accent px-3 py-1.5 text-sm font-medium text-white disabled:cursor-not-allowed disabled:opacity-40"
            >
              {busy === "approve" ? "Approving…" : "Approve"}
            </button>
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => void decide("deny")}
              className="rounded border border-border px-3 py-1.5 text-sm font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
            >
              {busy === "deny" ? "Denying…" : "Deny"}
            </button>
          </div>
        </>
      );
    } else if (status === "approved") {
      content = (
        <div
          role="status"
          className="mt-4 rounded-lg border border-green-300 bg-green-50 px-4 py-3 text-sm text-green-800"
        >
          <p className="font-medium">Device approved</p>
          <p className="mt-1">
            {data.label} is bound to {subject} and can sign requests as that identity.
          </p>
        </div>
      );
    } else if (status === "denied") {
      content = (
        <div
          role="status"
          className="mt-4 rounded-lg border border-border bg-surface-alt px-4 py-3 text-sm"
        >
          <p className="font-medium">Device login denied</p>
          <p className="mt-1 text-muted">
            {data.label} was not granted access — no device grant exists for this request.
          </p>
        </div>
      );
    } else {
      content = (
        <div
          role="status"
          className="mt-4 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-800"
        >
          <p className="font-medium">Device request expired</p>
          <p className="mt-1">
            This approval request is no longer valid. Run <code>offtake dev login</code> again to
            start a new one.
          </p>
        </div>
      );
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-surface px-4">
      <div className="w-full max-w-sm rounded-lg border border-border bg-white p-6 shadow-sm">
        <h1 className="text-lg font-semibold tracking-tight">Device login request</h1>
        <p className="mt-1 text-sm text-muted">
          A device is asking to bind its key to your identity on this stack.
        </p>
        {content}
      </div>
    </div>
  );
}
