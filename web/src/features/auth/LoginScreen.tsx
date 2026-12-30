import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ApiError, apiPost } from "../../app/api";
import { ErrorNotice } from "../../app/ErrorNotice";
import { useApi } from "../../app/useApi";

/** Presence booleans from GET /api/auth/methods — no config value ever reaches the client. */
interface Methods {
  password: boolean;
  oidc: boolean;
}

/** Same-origin path only; mirrors the server's _safe_next (no open redirect). */
function safeNext(value: string | null): string {
  if (value && value.startsWith("/") && !value.startsWith("//")) {
    return value;
  }
  return "/jobs";
}

/**
 * Login screen (add-login, design D6): sits outside the app shell — no nav,
 * no breadcrumb. It renders whatever the deployment configured: a password
 * form, an OIDC action, both, or explicit setup guidance when neither
 * method exists. Errors stay generic; the throttle message is shown as-is
 * so the operator knows to wait.
 */
export default function LoginScreen() {
  const { data: methods, error, loading, reload } = useApi<Methods>("/api/auth/methods");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [failure, setFailure] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();

  const next = safeNext(searchParams.get("next"));
  const providerFailed = searchParams.has("error");
  const unconfigured = methods !== null && !methods.password && !methods.oidc;
  const oidcHref = `/api/auth/oidc/start?next=${encodeURIComponent(next)}`;

  async function handleSubmit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitting(true);
    setFailure(null);
    try {
      await apiPost("/api/auth/login", { username, password });
      navigate(next, { replace: true });
    } catch (submitError) {
      if (submitError instanceof ApiError && submitError.status === 429) {
        setFailure(submitError.message);
      } else if (submitError instanceof ApiError && submitError.status === 401) {
        setFailure("Authentication failed. Check your username and password.");
      } else {
        setFailure(submitError instanceof Error ? submitError.message : "Sign-in failed. Try again.");
      }
      setSubmitting(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-surface px-4">
      <div className="w-full max-w-sm rounded-lg border border-border bg-white p-6 shadow-sm">
        <h1 className="text-lg font-semibold tracking-tight">Sign in to Offtake</h1>
        <p className="mt-1 text-sm text-muted">The control plane requires an authenticated session.</p>

        {error !== null ? (
          <div className="mt-4">
            <ErrorNotice message={error} onRetry={reload} title="Couldn’t load sign-in methods:" />
          </div>
        ) : null}

        {unconfigured ? (
          <div
            role="status"
            className="mt-4 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-800"
          >
            <p className="font-medium">No authentication method is configured.</p>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              <li>
                Local passwords: set <code>OFFTAKE_AUTH_USERS</code> (or <code>OFFTAKE_USERS_FILE</code>)
              </li>
              <li>
                Single sign-on: set <code>OFFTAKE_OIDC_ISSUER</code> and <code>OFFTAKE_OIDC_CLIENT_ID</code>
              </li>
            </ul>
            <p className="mt-2">Then restart the ui-api service.</p>
          </div>
        ) : null}

        {providerFailed ? (
          <p role="alert" className="mt-4 text-sm text-red-700">
            Sign-in failed. Please try again.
          </p>
        ) : null}

        {methods?.password ? (
          <form onSubmit={handleSubmit} className="mt-4 space-y-3">
            <div>
              <label htmlFor="login-username" className="block text-sm font-medium">
                Username
              </label>
              <input
                id="login-username"
                name="username"
                autoComplete="username"
                required
                value={username}
                onChange={(event) => setUsername(event.target.value)}
                className="mt-1 w-full rounded border border-border bg-surface px-3 py-2 text-sm"
              />
            </div>
            <div>
              <label htmlFor="login-password" className="block text-sm font-medium">
                Password
              </label>
              <input
                id="login-password"
                name="password"
                type="password"
                autoComplete="current-password"
                required
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                className="mt-1 w-full rounded border border-border bg-surface px-3 py-2 text-sm"
              />
            </div>
            {failure !== null ? (
              <p role="alert" className="text-sm text-red-700">
                {failure}
              </p>
            ) : null}
            <button
              type="submit"
              disabled={submitting}
              className="w-full rounded bg-fg px-3 py-2 text-sm font-medium text-surface hover:opacity-90 disabled:opacity-50"
            >
              {submitting ? "Signing in…" : "Sign in"}
            </button>
          </form>
        ) : null}

        {methods?.oidc ? (
          <a
            href={oidcHref}
            className={`block rounded border border-border bg-surface px-3 py-2 text-center text-sm font-medium hover:bg-surface-alt ${
              methods.password ? "mt-3" : "mt-4"
            }`}
          >
            Sign in with OpenID Connect
          </a>
        ) : null}

        {loading && methods === null && error === null ? (
          <p className="mt-4 text-sm text-muted">Loading…</p>
        ) : null}
      </div>
    </div>
  );
}
