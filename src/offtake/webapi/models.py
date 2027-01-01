"""Pydantic models for the published OpenAPI contract (adopt-fastapi-stack D4, api-docs).

Response models describe what each endpoint answers; request models feed
``openapi_extra`` so the document carries request schemas WITHOUT changing
live validation — handlers keep their own byte-identical checks
(characterization matrix first, D3: the envelope codes and messages must
not move). Store-defined payloads (catalog, lineage, blast radius,
artifacts, audit events) are modeled at their stable top level with
``extra="allow"``: their inner sections come from persisted documents and
are described, not re-declared here.
"""

from __future__ import annotations

import warnings
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

__all__ = [
    "ERROR_RESPONSES",
    "json_request",
]


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorEnvelope(BaseModel):
    """The uniform failure body: exactly ``{"error": {"code", "message"}}``."""

    error: ErrorBody


#: Attached at router level: every endpoint can fail with these envelopes.
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    status: {"model": ErrorEnvelope, "description": description}
    for status, description in (
        (400, "Invalid request (envelope code explains which rule failed)"),
        (401, "Authentication required or credential rejected"),
        (403, "Authenticated but not permitted for this route"),
        (404, "Route or resource not found"),
        (405, "Method not allowed for this path"),
    )
}


def json_request(model: type[BaseModel], *, required: bool = True) -> dict[str, Any]:
    """An operation-level ``openapi_extra`` carrying the ``requestBody``.

    Merged into the operation as-is (no runtime validation — handlers keep
    their own checks, D3), so the key itself must be present.
    """
    return {
        "requestBody": {
            "required": required,
            "content": {"application/json": {"schema": model.model_json_schema()}},
        }
    }


# --- common / public ---------------------------------------------------------


class HealthStatus(BaseModel):
    status: str


class VersionInfo(BaseModel):
    dbt_version: str | None


# --- auth family -------------------------------------------------------------


class SessionInfo(BaseModel):
    subject: str
    method: str
    roles: list[str]


class LoginSuccess(BaseModel):
    subject: str
    method: str


class LogoutAck(BaseModel):
    ok: bool


class AuthMethods(BaseModel):
    password: bool
    oidc: bool


class DeviceRequestCreated(BaseModel):
    request_id: str
    approval_url: str
    device_id: str
    label: str
    fingerprint: str


class DeviceRequestStatus(BaseModel):
    request_id: str
    status: str
    device_id: str
    label: str
    fingerprint: str
    subject: str | None = None


class DeviceDecision(BaseModel):
    status: str
    device_id: str
    label: str | None = None
    fingerprint: str | None = None
    subject: str | None = None


class DeviceGrant(BaseModel):
    """A stored device grant (add-dev-proxy D1); extra fields ride along."""

    model_config = ConfigDict(extra="allow")

    device_id: str
    subject: str
    label: str = ""
    created_at: str = ""
    revoked: bool = False


class DeviceList(BaseModel):
    devices: list[DeviceGrant]


class DeviceRevoked(BaseModel):
    device_id: str
    revoked: bool


class CredentialMeta(BaseModel):
    """Credential metadata; the store never exposes a hash or token."""

    model_config = ConfigDict(extra="allow")

    id: str | None = None
    name: str | None = None
    subject: str | None = None
    scopes: list[str] = []


class CredentialWithToken(BaseModel):
    credential: CredentialMeta
    token: str  # raw token returned exactly once (D5)


class CredentialOnly(BaseModel):
    credential: CredentialMeta


class CredentialList(BaseModel):
    credentials: list[CredentialMeta]


# --- reads family ------------------------------------------------------------


class JobPayload(BaseModel):
    name: str
    schedule: str | None = None
    dbt_args: list[str] = []
    target: str | None = None
    defer: bool = False
    freshness: bool = False
    docs_refresh: bool = False
    apply: bool = False
    environment: str


class JobsList(BaseModel):
    jobs: list[JobPayload]


class FreshnessSnapshot(BaseModel):
    produced_at: str | None = None
    results: Any = None  # persisted dbt freshness results, served as-is


class LineageGraph(BaseModel):
    """Stripped lineage graph from the newest snapshot manifest (D2)."""

    model_config = ConfigDict(extra="allow")


class CatalogDocument(BaseModel):
    """The persisted dbt catalog document, served as-is (design D3/D4)."""

    model_config = ConfigDict(extra="allow")


class EnvironmentEntry(BaseModel):
    model_config = ConfigDict(extra="allow")

    key: str
    has_manifest: bool = False
    has_catalog: bool = False
    last_written: str | None = None


class ProdStatus(BaseModel):
    seeded: bool = False
    last_written: str | None = None


class EnvironmentsContext(BaseModel):
    artifacts_root: str
    s3: bool
    dev_environment: str
    job_retries: int


class EnvironmentsPayload(BaseModel):
    environments: list[EnvironmentEntry]
    prod: ProdStatus
    context: EnvironmentsContext


# --- runs family -------------------------------------------------------------


class RunPayload(BaseModel):
    run_id: str | None = None
    job: str | None = None
    state: str | None = None
    status: str
    approval: str | None = None
    trigger: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    duration_seconds: float | None = None


class RunsList(BaseModel):
    runs: list[RunPayload]


class StepPayloadModel(BaseModel):
    task: str | None = None
    state: str | None = None
    status: str
    duration_seconds: float | None = None
    start_date: str | None = None


class RunDetail(BaseModel):
    run: RunPayload
    steps: list[StepPayloadModel]


class RunResults(BaseModel):
    run_id: str
    results: list[dict[str, Any]] | None = None
    logs: dict[str, str] | None = None


class StepLogPayload(BaseModel):
    """The live step-log tail window — exactly these five fields (add-run-log-pane).

    ``content`` is the served byte window of the step's latest-attempt log,
    ``next_offset`` the absolute byte end to pass back as ``?offset`` on the
    next poll, ``truncated`` true when bytes before the window were omitted.
    """

    run_id: str
    step: str
    content: str
    next_offset: int
    truncated: bool


class BlastRadius(BaseModel):
    """The run's persisted selection (lineage.blast_radius), served as-is."""

    model_config = ConfigDict(extra="allow")


class TriggerResult(BaseModel):
    run_id: str
    approval: str | None = None  # "pending" for a gated apply


class ApplyRequestRecord(BaseModel):
    """A persisted approval record (add-prod-apply-approval D2)."""

    model_config = ConfigDict(extra="allow")

    run_id: str | None = None
    job: str | None = None
    requester: str | None = None
    status: str | None = None


class ApplyRequestList(BaseModel):
    apply_requests: list[ApplyRequestRecord]


class ApplyDecision(BaseModel):
    """The approval record after one admin decision, served as-is."""

    model_config = ConfigDict(extra="allow")


class ArtifactDocument(BaseModel):
    """Any persisted JSON artifact under the D7 layout, served as-is."""

    model_config = ConfigDict(extra="allow")


# --- CI family ---------------------------------------------------------------

# The wire key IS "schema" (offtake_ci_<pr>), so the field keeps its name;
# pydantic's shadow notice is scoped away for exactly these two classes —
# doc-only models (D4), pinned pydantic in uv.lock.
with warnings.catch_warnings():
    warnings.filterwarnings("ignore", message='Field name "schema"', category=UserWarning)

    class CiCreated(BaseModel):
        v: int
        run_id: str
        pr: int
        schema: str  # pyrefly: ignore[bad-override] — wire key is "schema"
        status: str

    class CiRunRecord(BaseModel):
        v: int = 1
        run_id: str
        status: str
        exit_code: int | None = None
        pr: int | None = None
        schema: str | None = None  # pyrefly: ignore[bad-override] — wire key is "schema"
        queued_at: str | None = None
        started_at: str | None = None
        finished_at: str | None = None


class CiTopology(BaseModel):
    runner_available: bool
    warehouse_reachable: bool
    heartbeat_at: str | None = None


class ArtifactWritten(BaseModel):
    project: str
    env: str
    name: str
    written: bool


# --- events family (ci/events) ----------------------------------------------


class EventEnvelopePayload(BaseModel):
    """Documented payload shape; the committed envelope schema validates deliveries."""

    model_config = ConfigDict(extra="allow")

    pr: int
    branch: str
    commit: str
    project: str
    merged: bool | None = None  # required on pr.closed, per the envelope schema


class EventEnvelopeRequest(BaseModel):
    """The signed delivery body; handlers validate it against event-envelope-v1."""

    model_config = ConfigDict(extra="allow")

    v: int
    type: str
    id: str
    occurred_at: str
    payload: EventEnvelopePayload


class EventAction(BaseModel):
    kind: str
    exit_code: int


class EventAccepted(BaseModel):
    """A recorded delivery: the id, the replay flag, and the dispatched action (if any)."""

    event_id: str
    duplicate: bool
    action: EventAction | None = None


# --- admin family ------------------------------------------------------------


class RoleEntry(BaseModel):
    subject: str
    role: str


class RoleList(BaseModel):
    roles: list[RoleEntry]


class RoleAssignment(BaseModel):
    subject: str
    role: str | None = None
    previous: str | None = None


class AuditEventRecord(BaseModel):
    """One audit event (audit-event.v1), served as stored."""

    model_config = ConfigDict(extra="allow")


class AuditPage(BaseModel):
    events: list[AuditEventRecord]
    next_cursor: str | None = None


class AlertTestOutcome(BaseModel):
    sent: dict[str, Any]
    failed: dict[str, Any]


# --- request bodies (documentation only; handlers validate) ------------------


class LoginRequest(BaseModel):
    username: str
    password: str


class DeviceRequestCreate(BaseModel):
    device_id: str
    public_key: str
    label: str = ""


class WorkloadTokenRequest(BaseModel):
    token: str


class RolePutRequest(BaseModel):
    role: str


class CredentialIssueRequest(BaseModel):
    name: str
    scopes: list[str]
    subject: str | None = None


class ApplyDecisionRequest(BaseModel):
    reason: str | None = None


class SourceSpec(BaseModel):
    data: str  # base64-encoded gzip tar
    sha256: str | None = None


class CiCreateRequest(BaseModel):
    v: Literal[1]
    pr: int
    command: Literal["run", "build"]
    select: str | None = None
    full_refresh: bool = False
    skip_lint: bool = False
    source: SourceSpec


class ArtifactPostRequest(BaseModel):
    """Any JSON object; the manifest's own validation runs server-side."""

    model_config = ConfigDict(extra="allow")
