"""Machine credentials: the ``offtake credentials`` command group."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from offtake import artifacts, credentials

from .cli_core import EXIT_CONFIG, EXIT_OK

# --- machine credentials: `credentials issue|list|revoke|rotate` (D5) -------


def _fmt_ts(value: float | None, missing: str) -> str:
    if value is None:
        return missing
    return datetime.fromtimestamp(value, tz=UTC).isoformat(timespec="seconds")


def _require_credential_store(path: Path | str) -> bool:
    """list/revoke/rotate need an existing store (exit 2 otherwise); issue creates one."""
    if artifacts.is_s3_uri(str(path)):
        try:
            exists = artifacts.object_exists(str(path))
        except artifacts.ArtifactStoreError as e:
            print(f"offtake: credential store unavailable: {e}", file=sys.stderr)
            return False
    else:
        exists = Path(path).is_file()
    if exists:
        return True
    print(f"offtake: no credential store at {path} (create one with `offtake credentials issue`)", file=sys.stderr)
    return False


def cmd_credentials_issue(args: argparse.Namespace) -> int:
    unknown = [scope for scope in args.scope if scope not in credentials.SCOPE_NAMES]
    if unknown:
        valid = ", ".join(sorted(credentials.SCOPE_NAMES))
        print(f"offtake: unknown scope(s): {', '.join(unknown)} — valid scopes: {valid}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        _meta, token = credentials.CredentialStore(credentials.store_location()).issue(
            args.name, args.scope, subject=args.subject
        )
    except (OSError, artifacts.ArtifactStoreError) as e:
        print(f"offtake: could not write credential store: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(token)  # the token, alone, exactly once: operators capture it with TOKEN=$(...)
    return EXIT_OK


def cmd_credentials_list(args: argparse.Namespace) -> int:
    path = credentials.store_location()
    if not _require_credential_store(path):
        return EXIT_CONFIG
    for entry in credentials.CredentialStore(path).list():
        print(
            f"{entry['id']}  {entry['name']}  subject={entry['subject']}  scopes={','.join(entry['scopes'])}  "
            f"created={_fmt_ts(entry['created_at'], '-')}  expires={_fmt_ts(entry['expires_at'], 'never')}  "
            f"revoked={_fmt_ts(entry['revoked_at'], 'no')}"
        )
    return EXIT_OK


def cmd_credentials_revoke(args: argparse.Namespace) -> int:
    path = credentials.store_location()
    if not _require_credential_store(path):
        return EXIT_CONFIG
    try:
        meta = credentials.CredentialStore(path).revoke(args.credential_id)
    except credentials.UnknownCredential:
        print(f"offtake: unknown credential id {args.credential_id}", file=sys.stderr)
        return EXIT_CONFIG
    except (OSError, artifacts.ArtifactStoreError) as e:
        print(f"offtake: could not write credential store: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(f"revoked {meta['id']} ({meta['name']})")
    return EXIT_OK


def cmd_credentials_rotate(args: argparse.Namespace) -> int:
    path = credentials.store_location()
    if not _require_credential_store(path):
        return EXIT_CONFIG
    try:
        _meta, token = credentials.CredentialStore(path).rotate(args.credential_id)
    except credentials.UnknownCredential:
        print(f"offtake: unknown credential id {args.credential_id}", file=sys.stderr)
        return EXIT_CONFIG
    except (OSError, artifacts.ArtifactStoreError) as e:
        print(f"offtake: could not write credential store: {e}", file=sys.stderr)
        return EXIT_CONFIG
    print(token)  # the new token, alone, exactly once
    return EXIT_OK
