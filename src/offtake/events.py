"""CI event ingress: the signed ``POST /api/events`` contract (ci/events).

One vendor-neutral wire contract (design D1–D7): authenticate the delivery
(HMAC over ``"<timestamp>.<raw body>"``), validate the versioned envelope
against the committed JSON Schema, dedupe on the sender-unique event id,
dispatch the one side effect (merged-close schema cleanup) synchronously,
record the outcome in the artifact store, then offer the record to the
in-process audit sink.

This module stays free of :mod:`offtake.webapi` imports — the webapi
package's routers import it, so the dependency only ever points one way.
Errors come back as ``(status, envelope)`` tuples, the handler convention.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
from typing import Any

from . import artifacts

Json = dict[str, Any]

log = logging.getLogger(__name__)

SECRET_ENV = "OFFTAKE_EVENTS_SECRET"
PROJECT_DIR_ENV = "OFFTAKE_PROJECT_DIR"
TIMESTAMP_HEADER = "X-Offtake-Timestamp"
SIGNATURE_HEADER = "X-Offtake-Signature"
SIGNATURE_PREFIX = "sha256="
WINDOW_S = 300
SUPPORTED_VERSION = 1
EVENT_TYPES = ("pr.opened", "pr.pushed", "pr.closed")
JSON_CONTENT_TYPE = "application/json"

AuditSink = Callable[[Json], None]
_audit_sink: AuditSink | None = None


def set_audit_sink(sink: AuditSink | None) -> None:
    """Register the in-process audit sink called once per recorded event (D7).

    ``add-audit-log`` owns registration and persistence; this change only
    defines the call point and its never-propagate semantics.
    """
    global _audit_sink
    _audit_sink = sink


def _error(status: int, code: str, message: str) -> tuple[int, Json]:
    return status, {"error": {"code": code, "message": message}}


def _accepted(event_id: str, duplicate: bool, action: Json | None) -> tuple[int, Json]:
    payload: Json = {"event_id": event_id, "duplicate": duplicate}
    if action is not None:
        payload["action"] = action
    return 200, payload


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


# --- envelope contract (D2) ------------------------------------------------


@lru_cache(maxsize=1)
def _validator() -> Any:
    """The committed envelope schema, loaded from the package resources."""
    from jsonschema import Draft202012Validator

    schema_path = files("offtake").joinpath("schemas").joinpath("event-envelope-v1.json")
    return Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))


def envelope_errors(data: Any) -> list[str]:
    """Schema-violation messages for one envelope; empty when it conforms."""
    errors = sorted(_validator().iter_errors(data), key=lambda e: tuple(str(p) for p in e.absolute_path))
    return [f"{'.'.join(str(p) for p in error.absolute_path) or 'envelope'}: {error.message}" for error in errors]


# --- authentication (D3) ---------------------------------------------------


def _check_content_type(headers: Mapping[str, str]) -> tuple[int, Json] | None:
    media_type = headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != JSON_CONTENT_TYPE:
        return _error(415, "unsupported_media_type", f"Content-Type must be {JSON_CONTENT_TYPE}")
    return None


def _verify_signature(headers: Mapping[str, str], body: bytes | None) -> tuple[int, Json] | None:
    """Signature and timestamp check (D3): fail closed, before any parsing."""
    secret = os.environ.get(SECRET_ENV, "").strip()
    if not secret:
        return _error(503, "events_disabled", f"{SECRET_ENV} is not configured; the event endpoint is disabled")
    timestamp = headers.get(TIMESTAMP_HEADER.lower())
    provided = headers.get(SIGNATURE_HEADER.lower())
    if timestamp is None or provided is None:
        return _error(401, "invalid_signature", f"missing {TIMESTAMP_HEADER} or {SIGNATURE_HEADER} header")
    try:
        int(timestamp)
    except ValueError:
        return _error(401, "invalid_signature", f"{TIMESTAMP_HEADER} must be Unix seconds")
    expected = SIGNATURE_PREFIX + hmac.new(
        secret.encode("utf-8"), timestamp.encode("utf-8") + b"." + (body or b""), sha256
    ).hexdigest()
    try:
        matches = hmac.compare_digest(expected, provided)
    except TypeError:  # non-ASCII header value can never equal a hex digest
        matches = False
    if not matches:
        return _error(401, "invalid_signature", "signature verification failed")
    if abs(time.time() - int(timestamp)) > WINDOW_S:
        return _error(401, "stale_timestamp", f"{TIMESTAMP_HEADER} is more than {WINDOW_S}s from server time")
    return None


# --- dispatch (D6) ---------------------------------------------------------


def _dispatch_cleanup(pr: int) -> int:
    """Run ``offtake ci cleanup --pr <n>`` synchronously; its exit code (0/1/2)."""
    project_dir = os.environ.get(PROJECT_DIR_ENV, ".")
    result = subprocess.run(
        [sys.executable, "-m", "offtake.cli", "ci", "cleanup", "--project", project_dir, "--pr", str(pr)],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        stderr = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        log.warning("ci cleanup for PR %s exited %s: %s", pr, result.returncode, stderr[-500:])
    return result.returncode


def _emit(record: Json) -> None:
    """Offer the recorded event to the audit sink; never propagate (D7)."""
    if _audit_sink is None:
        return
    try:
        _audit_sink(record)
    except Exception:
        event_id = record.get("envelope", {}).get("id") if isinstance(record.get("envelope"), dict) else None
        log.exception("audit sink raised for event %s", event_id)


# --- pipeline (D4) ---------------------------------------------------------


def handle_event(headers: Mapping[str, str], body: bytes | None, store_root: str) -> tuple[int, Json]:
    """One delivery through the ordered pipeline (D4).

    method → content-type → signature/timestamp → schema → version/type →
    dedupe → dispatch → record → emit. The event id is consumed only by a
    successful record, so failed deliveries stay retryable and successful
    ones replay verbatim from the stored outcome.
    """
    lower = {str(name).lower(): str(value) for name, value in headers.items()}
    failure = _check_content_type(lower)
    if failure is not None:
        return failure
    failure = _verify_signature(lower, body)
    if failure is not None:
        return failure
    if not body:
        return _error(400, "invalid_envelope", "body must be a JSON object")
    try:
        data = json.loads(body)
    except ValueError:
        return _error(400, "invalid_envelope", "body must be a JSON object")
    if not isinstance(data, dict):
        return _error(400, "invalid_envelope", "envelope must be a JSON object")
    problems = envelope_errors(data)
    if problems:
        return _error(400, "invalid_envelope", problems[0])
    if data["v"] != SUPPORTED_VERSION:
        return _error(
            400,
            "unsupported_version",
            f"unsupported event version {data['v']!r}: this server supports version {SUPPORTED_VERSION}",
        )
    event_type = data["type"]
    if event_type not in EVENT_TYPES:
        return _error(400, "unknown_event_type", f"unknown event type {event_type!r}; supported: {', '.join(EVENT_TYPES)}")
    payload = data["payload"]
    project = payload["project"]
    # The store path's project segment: schema-valid can still be a
    # traversal (".."), so reject anything that is not one plain segment.
    if project in (".", "..") or any(char in project for char in "/\\\x00"):
        return _error(400, "invalid_envelope", "payload.project must be a single path segment")
    event_id = data["id"]
    try:
        if artifacts.event_exists(store_root, project, event_id):
            stored: Json = artifacts.read_event(store_root, project, event_id) or {}
            return _accepted(event_id, True, stored.get("action"))
    except (artifacts.ArtifactStoreError, OSError) as exc:
        return _error(500, "event_store_unavailable", f"event store unavailable: {exc}")
    action: Json | None = None
    if event_type == "pr.closed" and payload.get("merged") is True:
        exit_code = _dispatch_cleanup(payload["pr"])
        if exit_code != 0:
            return _error(500, "action_failed", f"cleanup for PR {payload['pr']} failed with exit code {exit_code}")
        action = {"kind": "schema_cleanup", "exit_code": exit_code}
    record: Json = {"envelope": data, "recorded_at": _now(), "action": action}
    try:
        artifacts.write_event(store_root, project, event_id, record)
    except (artifacts.ArtifactStoreError, OSError) as exc:
        # D4 step 8: id not consumed. A merged cleanup already ran and is
        # idempotent — no re-dispatch needed on retry.
        log.warning("event record write failed for %s: %s", event_id, exc)
        return _error(500, "event_store_unavailable", f"event store unavailable: {exc}")
    _emit(record)
    return _accepted(event_id, False, action)
