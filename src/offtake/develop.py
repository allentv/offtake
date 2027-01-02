"""The bounded server-side develop loop: compile, preview, freshness (add-develop-preview).

``validate`` is a pure function over raw request bytes and raises the uniform
envelope (``ApiError``) for every rejection; only a fully validated request
reaches the executor, which spawns dbt as an argv-list child (``shell=False``,
``start_new_session=True``) in a per-request scratch dir under a child-only
derived identity environment — the server process's ``os.environ`` is never
mutated (design D3). dbt's own failures are data: ``200 {"ok": false,
"errors": [...]}``, never an envelope.

Bounds: one monotonic deadline per request (identity-lease wait + slot wait
+ every spawn), the per-identity store lease before a global slot (design
D5: the lease, not a process lock, is what serializes one developer's
executions across replicas — a crashed holder blocks its identity for at
most one lease TTL), and a per-request scratch dir removed in ``finally``.
Everything dbt writes is parsed in
:mod:`offtake.develop_adapters`, whose contract tests pin dbt-oss 2.0.15's
observed shapes (the runner's pin).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from . import artifacts, develop_lease, metrics, profiles
from .develop_adapters import (
    MAX_RESPONSE_BYTES,
    _cap_rows,
    _compiled_sql,
    _find_node,
    _find_source,
    _freshness_errors,
    _read_json,
    _run_errors,
    _stderr_errors,
    _tail,
    adapt_freshness,
    adapt_show,
)
from .webapi.payloads import PROJECT_DIR_ENV, ApiError, Json

__all__ = [
    "DBT",
    "DEFAULT_SLOTS",
    "DEVELOP_ROOT_ENV",
    "LIMIT_DEFAULT",
    "LIMIT_MAX",
    "MAX_BODY_BYTES",
    "MAX_RESPONSE_BYTES",
    "MAX_SELECTOR",
    "SLOTS_ENV",
    "TIMEOUTS",
    "adapt_freshness",
    "adapt_show",
    "child_env",
    "handle",
    "reset_bounds",
    "validate",
]

# Module-level seams (tests monkeypatch these): the dbt executable, the
# per-action timeout budget, and the lazily-built serialization primitives.
DBT = "dbt"
SLOTS_ENV = "OFFTAKE_DEVELOP_SLOTS"  # read on first use, never cached across reset_bounds()
DEFAULT_SLOTS = 2
DEVELOP_ROOT_ENV = "OFFTAKE_DEVELOP_ROOT"  # scratch parent; system temp when unset

MAX_BODY_BYTES = 64 * 1024  # request body cap (413 request_too_large)
MAX_SELECTOR = 256
# Spec pattern ^[A-Za-z_][A-Za-z0-9_.-]*$ — fullmatch (not $) so a trailing
# newline cannot slip past Python's end-of-string quirk.
SELECTOR_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]*")

TIMEOUTS: dict[str, float] = {"compile": 60.0, "preview": 120.0, "freshness": 120.0}
LIMIT_DEFAULT = 100
LIMIT_MAX = 1000
_ALLOWED_FIELDS: dict[str, frozenset[str]] = {
    "compile": frozenset({"select"}),
    "preview": frozenset({"select", "limit"}),
    "freshness": frozenset({"select"}),
}
_SELECT_REQUIRED = ("compile", "preview")


# --- request validation (pure; every rejection raises before any spawn) -----


def validate(action: str, body: bytes | None) -> tuple[str | None, int]:
    """Validate one raw request body; returns ``(select, limit)``.

    Checks in the contract's order: body cap -> JSON object -> only the
    endpoint's own fields -> selector shape -> limit coercion. Every
    rejection raises the uniform envelope — the execution path is never
    reached for an invalid request.
    """
    if body is not None and len(body) > MAX_BODY_BYTES:
        raise ApiError(413, "request_too_large", f"request body exceeds {MAX_BODY_BYTES} bytes")
    if not body:
        raise ApiError(400, "invalid_request", "request body must be a JSON object")
    try:
        data = json.loads(body)
    except ValueError:
        raise ApiError(400, "invalid_request", "request body must be JSON") from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_request", "request body must be a JSON object")
    unknown = sorted(set(data) - _ALLOWED_FIELDS[action])
    if unknown:
        raise ApiError(400, "invalid_request", f"unknown field(s): {', '.join(unknown)}")
    return _validate_select(action, data), _validate_limit(action, data)


def _validate_select(action: str, data: dict) -> str | None:
    if "select" not in data:
        if action in _SELECT_REQUIRED:
            raise ApiError(400, "invalid_request", "select is required")
        return None
    value = data["select"]
    if not isinstance(value, str):
        raise ApiError(400, "invalid_selector", "select must be a node name string")
    if len(value) > MAX_SELECTOR:
        raise ApiError(400, "invalid_selector", f"select exceeds {MAX_SELECTOR} characters")
    if SELECTOR_RE.fullmatch(value) is None:
        raise ApiError(
            400,
            "invalid_selector",
            "select must be one exact manifest name matching [A-Za-z_][A-Za-z0-9_.-]*",
        )
    return value


def _validate_limit(action: str, data: dict) -> int:
    if action != "preview":
        return LIMIT_DEFAULT
    value = data.get("limit")
    if value is None:
        return LIMIT_DEFAULT
    invalid = ApiError(400, "invalid_limit", f"limit must be an integer between 1 and {LIMIT_MAX}")
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise invalid
    if isinstance(value, float) and not value.is_integer():
        raise invalid
    limit = int(value)
    if not 1 <= limit <= LIMIT_MAX:
        raise invalid
    return limit


# --- execution primitives (module seams; none-on-first-use, reset for tests) -

_STATE_LOCK = threading.Lock()
_SLOTS: threading.BoundedSemaphore | None = None
_INFLIGHT = 0


def _slots() -> threading.BoundedSemaphore:
    global _SLOTS
    with _STATE_LOCK:
        if _SLOTS is None:
            try:
                count = int(os.environ.get(SLOTS_ENV, ""))
            except ValueError:
                count = DEFAULT_SLOTS
            _SLOTS = threading.BoundedSemaphore(count if count >= 1 else DEFAULT_SLOTS)
        return _SLOTS


def reset_bounds() -> None:
    """Re-initialize the slot semaphore (test seam; the identity lease lives in the store)."""
    global _INFLIGHT, _SLOTS
    with _STATE_LOCK:
        _SLOTS = None
        _INFLIGHT = 0


def inflight() -> int:
    """Develop slots currently occupied (metrics scrape seam; design D5)."""
    with _STATE_LOCK:
        return _INFLIGHT


def _occupy(delta: int) -> None:
    """Enter/leave one slot around its acquisition (in-flight gauge)."""
    global _INFLIGHT
    with _STATE_LOCK:
        _INFLIGHT += delta


def _acquire(primitive: threading.BoundedSemaphore, deadline: float, action: str) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not primitive.acquire(timeout=remaining):
        metrics.inc("offtake_develop_timeouts_total")
        raise ApiError(504, "execution_timeout", _timeout_message(action))


def _timeout_message(action: str) -> str:
    return f"{action} exceeded its {TIMEOUTS[action]:g}s time limit"


def _spawn(
    argv: list[str], *, cwd: Path, env: dict[str, str], deadline: float, action: str
) -> tuple[int, str, str]:
    """Run one dbt child bounded by the request deadline; returns (code, stdout, stderr)."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        metrics.inc("offtake_develop_timeouts_total")
        raise ApiError(504, "execution_timeout", _timeout_message(action))
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            env=env,
            shell=False,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        raise ApiError(500, "internal_error", f"cannot start dbt: {exc}") from exc
    try:
        out, err = proc.communicate(timeout=remaining)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        metrics.inc("offtake_develop_timeouts_total")
        raise ApiError(504, "execution_timeout", _timeout_message(action)) from None
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    """SIGTERM the process group, then SIGKILL, and reap — never leave a child."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        pass
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def child_env(subject: str) -> dict[str, str]:
    """The child-only derived environment for one identity (D3).

    os.environ copy + OFFTAKE_DEV_USER (sanitized) + the dev workspace's
    OFFTAKE_DEV_PATH/OFFTAKE_DEV_SCHEMA from the render_target chokepoint
    (path only when the warehouse has one), workspace dir ensured idempotently.
    The server process's own environment is never touched. Raises
    ProfileError when the identity cannot reach a workspace.
    """
    user = profiles.sanitize_identifier(subject)
    workspace = profiles.render_target(dev_user=user)
    derived = {profiles.DEV_SCHEMA_ENV: workspace["schema"]}
    if "path" in workspace:  # server warehouses derive a schema only (D3)
        # Absolutize against the server's cwd: dbt runs with cwd=project,
        # so a relative path would otherwise resolve somewhere else.
        derived[profiles.DEV_PATH_ENV] = str(Path(workspace["path"]).resolve())
    profiles.ensure_workspace_dir(derived)
    env = dict(os.environ)
    env[profiles.DEV_USER_ENV] = user
    env.update(derived)
    return env


# --- the request flow --------------------------------------------------------


@dataclass
class _Context:
    action: str
    select: str | None
    limit: int
    env: dict[str, str]
    environment: str
    scratch: Path
    project: Path
    deadline: float
    started: float


def handle(action: str, body: bytes | None, subject: str) -> tuple[int, Json]:
    """Validate and execute one develop action; ``(200, payload)`` or ApiError.

    One monotonic deadline bounds the whole request (identity-lease wait +
    slot wait + every spawn); same-identity requests serialize on the store
    lease (acquired before a global slot, so no circular wait), which holds
    across processes and replicas (design D5). A lease not taken inside the
    window answers the same 504 ``execution_timeout`` as any other bound.
    """
    select, limit = validate(action, body)
    started = time.monotonic()
    deadline = started + TIMEOUTS[action]
    try:
        lease = develop_lease.acquire(subject, deadline)
    except develop_lease.LeaseTimeout:
        metrics.inc("offtake_develop_timeouts_total")
        raise ApiError(504, "execution_timeout", _timeout_message(action)) from None
    slots = _slots()
    try:
        _acquire(slots, deadline, action)
        _occupy(1)
        try:
            try:
                env = child_env(subject)
            except profiles.ProfileError as exc:
                raise ApiError(400, "invalid_request", str(exc)) from exc
            ctx = _Context(
                action=action,
                select=select,
                limit=limit,
                env=env,
                environment=artifacts.dev_environment(env[profiles.DEV_USER_ENV]) or "dev",
                scratch=_scratch_dir(),
                project=Path(os.environ.get(PROJECT_DIR_ENV, ".")).resolve(),
                deadline=deadline,
                started=started,
            )
            try:
                payload = _run(ctx)
            finally:
                shutil.rmtree(ctx.scratch, ignore_errors=True)
        finally:
            _occupy(-1)
            slots.release()
    finally:
        lease.release()
    return 200, payload


def _scratch_dir() -> Path:
    root = os.environ.get(DEVELOP_ROOT_ENV) or None
    return Path(tempfile.mkdtemp(prefix="offtake-develop-", dir=root))


def _argv(parts: list[str], ctx: _Context) -> list[str]:
    return [
        DBT,
        *parts,
        "--project-dir",
        str(ctx.project),
        "--profiles-dir",
        str(ctx.project),
        "--target-path",
        str(ctx.scratch),
        "--log-path",
        str(ctx.scratch),
    ]


def _run(ctx: _Context) -> Json:
    # 1. parse (bounded by the same deadline): the allowlist needs the manifest.
    code, _, err = _spawn(_argv(["parse", "--quiet"], ctx), cwd=ctx.project, env=ctx.env, deadline=ctx.deadline, action=ctx.action)
    manifest = _read_json(ctx.scratch / "manifest.json")
    fallback = ctx.select or "project"
    if code != 0:
        errors = _run_errors(ctx.scratch, manifest, fallback, err) or _stderr_errors(err, fallback)
        return _failure(ctx, errors)
    # 2. exact-name resolution against the parsed manifest — before any action spawn.
    if ctx.action == "freshness":
        if ctx.select and _find_source(manifest, ctx.select) is None:
            raise ApiError(404, "not_found", f"no source named {ctx.select!r} in the parsed manifest")
        return _freshness(ctx, manifest)
    node = _find_node(manifest, ctx.select or "")
    if node is None:
        raise ApiError(404, "not_found", f"no manifest node named {ctx.select!r}")
    if ctx.action == "compile":
        return _compile(ctx, manifest, node)
    return _preview(ctx, manifest, node)


def _compile(ctx: _Context, manifest: Json, node: Json) -> Json:
    code, _, err = _spawn(
        _argv(["compile", "--select", ctx.select or "", "--quiet"], ctx),
        cwd=ctx.project, env=ctx.env, deadline=ctx.deadline, action=ctx.action,
    )
    if code != 0:
        errors = _run_errors(ctx.scratch, manifest, ctx.select or "", err) or _stderr_errors(err, ctx.select or "")
        return _failure(ctx, errors)
    # compile rewrites the scratch manifest — read the compiled SQL from it.
    rewritten = _read_json(ctx.scratch / "manifest.json") or manifest
    sql = _compiled_sql(ctx.scratch, rewritten, ctx.select or "")
    if sql is None:
        return _failure(ctx, [{"node": ctx.select or "", "message": "dbt compiled the node but wrote no compiled SQL"}])
    return {
        "ok": True,
        "select": ctx.select,
        "node": str(node.get("name") or ctx.select),
        "environment": ctx.environment,
        "compiled_sql": sql,
        "duration_seconds": _elapsed(ctx.started),
    }


def _preview(ctx: _Context, manifest: Json, node: Json) -> Json:
    code, out, err = _spawn(
        _argv(["show", "--select", ctx.select or "", "--limit", str(ctx.limit), "--output", "json", "--quiet"], ctx),
        cwd=ctx.project, env=ctx.env, deadline=ctx.deadline, action=ctx.action,
    )
    if code != 0:
        errors = _run_errors(ctx.scratch, manifest, ctx.select or "", err) or _stderr_errors(err, ctx.select or "")
        return _failure(ctx, errors)
    rows = adapt_show(out)
    if rows is None:
        return _failure(ctx, [{"node": ctx.select or "", "message": f"dbt show produced no JSON rows: {_tail(out, 3)}"}])
    payload: Json = {
        "ok": True,
        "select": ctx.select,
        "node": str(node.get("name") or ctx.select),
        "environment": ctx.environment,
        "rows": rows,
        "row_count": len(rows),
        "limit": ctx.limit,
        "truncated": False,
        "duration_seconds": _elapsed(ctx.started),
    }
    return _cap_rows(payload)


def _freshness(ctx: _Context, manifest: Json) -> Json:
    parts = ["source", "freshness", "--quiet"]
    if ctx.select:  # dbt matches a whole source only through its source: syntax
        parts += ["--select", f"source:{ctx.select}"]
    code, _, err = _spawn(_argv(parts, ctx), cwd=ctx.project, env=ctx.env, deadline=ctx.deadline, action=ctx.action)
    results = adapt_freshness(ctx.scratch, manifest)
    if code != 0:
        return _failure(ctx, _freshness_errors(results, manifest, err, ctx.select))
    return {"ok": True, "results": results, "duration_seconds": _elapsed(ctx.started)}


def _failure(ctx: _Context, errors: list[Json]) -> Json:
    payload: Json = {"ok": False}
    if ctx.action in ("compile", "preview"):
        payload["select"] = ctx.select
    payload["errors"] = errors
    payload["duration_seconds"] = _elapsed(ctx.started)
    return payload


def _elapsed(started: float) -> float:
    return round(time.monotonic() - started, 3)
