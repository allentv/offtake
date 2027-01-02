# Authentication

The control plane and its API sit behind an explicit login: every API route
except health, the version pin (`GET /api/version`) and the auth routes
returns the standard 401 envelope without a session, and the SPA sends
signed-out deep links to `/login` instead of rendering protected content.
Sign in with whichever method the deployment configures — a local
password, OIDC, or both. Screens and endpoints: [ui.md](ui.md).

## Local passwords

Accounts are configured as **one-way verifier lines** — the configuration
never contains a password, only a PBKDF2 hash. Two places to put them:

- `OFFTAKE_AUTH_USERS` — the lines themselves, newline-separated
  (compose uses this for the local-dev default)
- `OFFTAKE_USERS_FILE` — a file of the same lines

Line format:

```
<username>:pbkdf2_sha256$<iterations>$<salt-hex>$<digest-hex>
```

Generate one:

```bash
python3 - <<'EOF'
import hashlib, secrets
password = b"choose-a-strong-password"
salt = secrets.token_bytes(16)
digest = hashlib.pbkdf2_hmac("sha256", password, salt, 600_000)
print(f"myuser:pbkdf2_sha256$600000${salt.hex()}${digest.hex()}")
EOF
```

Export it where `ui-api` reads it (single quotes keep `$` literal) and
restart the service:

```bash
export OFFTAKE_AUTH_USERS='myuser:pbkdf2_sha256$600000$…'   # or put it in .env
docker compose up -d --force-recreate ui-api
```

**Local-dev default:** compose ships a verifier for `offtake` / `offtake`
so the fresh-clone flow still works — the same posture as Airflow's
default REST credential. **Override it before exposing the stack.**

Malformed lines are skipped with a warning: a typo can never log anyone
in, and the server still starts.

## OIDC (single sign-on)

Generic authorization-code flow with PKCE — everything provider-specific
comes from the provider's discovery document, so Keycloak, Okta, Google
and Azure AD all work with the same configuration:

| Variable | Required | Purpose |
|---|---|---|
| `OFFTAKE_OIDC_ISSUER` | to enable OIDC | issuer base URL |
| `OFFTAKE_OIDC_CLIENT_ID` | to enable OIDC | OAuth client id |
| `OFFTAKE_OIDC_CLIENT_SECRET` | when the provider issues one | client secret for the token exchange |
| `OFFTAKE_OIDC_SCOPES` | no — default `openid profile email` | requested scopes |
| `OFFTAKE_OIDC_REDIRECT_URI` | no — default `http://localhost:8081/api/auth/oidc/callback` | registered callback; behind the proxy set it to `https://<host>/api/auth/oidc/callback` |

Issuer **and** client id must both be set for the login screen to offer
"Sign in with OpenID Connect". Register `<OFFTAKE_OIDC_REDIRECT_URI>` as
the provider's callback URL. The ID token is validated with an RS256
signature plus `iss`, `aud`, `exp` and the `nonce` bound to the
authorization request.

## Machine credentials (bearer tokens)

Programmatic clients (CI, scripts) authenticate with `Bearer otk_…`
tokens backed by the machine-credential store — one-way hashes only,
revealed exactly once at issuance ([ci.md](ci.md)). That store derives
from the artifact store root at `<root>/control-plane/credentials.json`
(a filesystem path or `s3://` prefix, [architecture.md](architecture.md));
`OFFTAKE_CREDENTIALS_FILE` overrides the location with an explicit path
or `s3://` URI. The store survives restarts with the root, and one that
cannot be reached rejects the request with `503 store_unavailable` —
never a silent pass.

## Sessions

- Server-side token in an **`HttpOnly`** cookie (`SameSite=Lax`), default
  TTL 24 hours — `OFFTAKE_SESSION_TTL` takes seconds.
- The header's **Log out** control revokes the session and clears the
  cookie.
- A `ui-api` restart signs everyone out: session state is process-local
  (one process serves one deployment).
- `GET /api/auth/session` reports `{"subject": …, "method": "password" |
  "oidc"}` — the identity seam future per-user dev identity builds on.

## Failures and throttling

- After **5 failed** login attempts the (client, username) pair is blocked
  for **60 seconds**; until then every attempt — correct credentials
  included — gets a `429` `throttled` envelope naming the wait.
- Wrong password and unknown account return the **same** `401`
  `invalid_credentials` envelope; the UI shows one generic message. No
  account enumeration, in the response or the logs.
- A failed or rejected OIDC callback lands back on `/login` with an error
  and no session.

## Nothing configured

With neither method configured the login screen shows setup guidance
naming these variables instead of a form, and every API route except
health/version/auth still demands a session. Related:
[install.md](install.md) (env table), [ui.md](ui.md) (endpoints).