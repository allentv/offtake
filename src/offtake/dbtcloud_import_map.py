"""dbt Cloud job -> Offtake jobspec mapping core (add-dbcloud-import D2/D4/D7).

Every key of an input job is accounted for exactly once: a registered
handler maps it, the ignored-metadata set silences bookkeeping fields, or
the catch-all warns naming job + attribute + outcome. Emitted per-job keys
are a subset of the jobspec v1 allowlist by construction; ``execute_steps``
strings are tokenized with ``shlex`` and never executed (D4); prod-target
handling happens here in the mapper, never as a post-pass (D7).
"""

from __future__ import annotations

import shlex
from collections.abc import Callable

# dbt Cloud day-numbering: 0 = Sunday ... 6 = Saturday, i.e. identical to
# POSIX cron's day-of-week field (0/7 = Sunday ... 6 = Saturday), so the
# mapping is the identity with 7 folded to 0. Pinned against dbt-labs'
# official Terraform provider schema ("List of days of week as numbers
# (0 = Sunday, 7 = Saturday)"):
# https://github.com/dbt-labs/terraform-provider-dbtcloud/blob/main/pkg/framework/objects/job/schema.go
# (The official OpenAPI spec types `days` as bare integers without labels;
# the provider schema is the most specific dbt-labs-published statement.)

CRON_SHORTHAND = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

# Schedule `type` values that carry a usable cron. interval_cron (and any
# future non-cron type) imports as manual-only with a warning, per spec.
CRON_SCHEDULE_TYPES = frozenset({"custom_cron", "every_day", "days_of_week"})

SCHEDULE_KEYS = frozenset({"cron", "type", "days", "date", "time", "timezone"})

# Recognized non-behavioral metadata, ignored without warning — pinned by
# spec to exactly these plus timestamps.
IGNORED_METADATA = frozenset(
    {
        "id",
        "account_id",
        "project_id",
        "job_type",
        "dbt_version",
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
    }
)

# Warning outcomes (D5 format: attribute, then this outcome text).
OUT_CATCHALL = "unsupported: not imported (unrecognized attribute)"
OUT_TRIGGER = "unsupported: trigger wiring is not imported"
OUT_THREADS = "unsupported: thread count is not imported (dbt project default applies)"
OUT_DESC = "unsupported: description is not imported"
OUT_ENVREF = "not imported: environment reference — migrate the environment manually"
OUT_EXEC = "unsupported: execution settings are not imported"
OUT_NOTIF = "unsupported: notification settings are not imported"
OUT_RUNLINT = "unsupported: lint configuration is not imported"
OUT_COMPARE = "not imported: Offtake CI always builds state:modified+"
OUT_SKIPPED = "skipped: deleted job (state: 2)"
OUT_TZ = "not imported: Offtake evaluates cron schedules in UTC"
OUT_MANUAL_NO_SCHEDULE = "manual: no schedule found (absent cron)"
OUT_MANUAL_CRON = "manual: absent or unparseable cron schedule"
OUT_PROD = "prod target: emitted as a prod-apply job (apply: true) — Offtake apply jobs build state:modified+"
OUT_DROP_SELECT = "dropped: prod apply jobs build state:modified+ and do not use a selection"


class _State:
    """Per-job mapping state: output fields plus ordered warnings."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.schedule: str | None = None
        self.select: str | None = None
        self.settings_target: str | None = None
        self.cmd_target: str | None = None
        self.full_refresh = False
        self.mapped_command = False
        self.defer = False
        self.docs = False
        self.apply = False
        self._compare_warned = False
        self.warnings: list[tuple[str, str, str]] = []

    def warn(self, attribute: str, outcome: str) -> None:
        self.warnings.append((self.name, attribute, outcome))

    def warn_compare(self) -> None:
        """The one compare_changes_flags warning per job (Deduped across triggers)."""
        if not self._compare_warned:
            self._compare_warned = True
            self.warn("compare_changes_flags", OUT_COMPARE)


def _schedule_enabled(job: dict) -> bool:
    triggers = job.get("triggers")
    if isinstance(triggers, dict):
        return bool(triggers.get("schedule", True))
    return True


def _expand_cron(cron: object) -> str | None:
    """Return a 5-field cron expression, or None if absent/unparseable."""
    if not isinstance(cron, str):
        return None
    expr = cron.strip()
    if not expr:
        return None
    if expr.startswith("@"):
        expr = CRON_SHORTHAND.get(expr, "")
        if not expr:
            return None
    fields = expr.split()
    if len(fields) != 5:
        return None
    return " ".join(fields)


def _encode_days(days: object) -> str | None:
    """Cloud day numbers -> POSIX day-of-week field; None if unparseable."""
    if not isinstance(days, list):
        return None
    norm: set[int] = set()
    for d in days:
        if isinstance(d, bool) or not isinstance(d, int) or d < 0 or d > 7:
            return None
        norm.add(0 if d == 7 else d)  # 7 = Sunday (POSIX); fold to canonical 0
    if not norm or norm == set(range(7)):
        return "*"  # absent or full week
    return ",".join(str(d) for d in sorted(norm))


def _h_schedule(job: dict, st: _State) -> None:
    if not _schedule_enabled(job):
        return  # manual-only, no warning: scheduling is switched off
    sched = job.get("schedule")
    if sched is None:
        st.warn("schedule", OUT_MANUAL_NO_SCHEDULE)
        return
    if not isinstance(sched, dict):
        st.warn("schedule", "manual: unrecognized schedule value")
        return
    for key in sched:
        if key not in SCHEDULE_KEYS:
            st.warn(f"schedule.{key}", OUT_CATCHALL)
    date = sched.get("date")
    date = date if isinstance(date, dict) else {}
    stype = sched.get("type") or date.get("type")
    if stype is not None and stype not in CRON_SCHEDULE_TYPES:
        st.warn("schedule", f"manual: schedule type {stype!r} is not a cron schedule")
        return
    tz = sched.get("timezone")
    if isinstance(tz, str) and tz and tz.upper() != "UTC":
        st.warn("schedule.timezone", OUT_TZ)
    cron = _expand_cron(sched.get("cron") or date.get("cron"))
    if cron is None:
        st.warn("schedule", OUT_MANUAL_CRON)
        return
    days = sched.get("days") or date.get("days")
    if days is not None:
        dow = _encode_days(days)
        if dow is None:
            st.warn("schedule", f"manual: unparseable schedule.days {days!r}")
            return
        fields = cron.split()
        fields[4] = dow
        cron = " ".join(fields)
    st.schedule = cron


def _h_triggers(job: dict, st: _State) -> None:
    triggers = job.get("triggers")
    if triggers is None:
        return
    if not isinstance(triggers, dict):
        st.warn("triggers", OUT_CATCHALL)
        return
    for key in triggers:
        if key == "schedule":
            continue  # the toggle is consumed by the schedule handler
        st.warn(f"triggers.{key}", OUT_TRIGGER)


def _h_settings(job: dict, st: _State) -> None:
    settings = job.get("settings")
    if settings is None:
        return
    if not isinstance(settings, dict):
        st.warn("settings", OUT_CATCHALL)
        return
    for key, value in settings.items():
        if key == "target_name":
            if isinstance(value, str) and value:
                st.settings_target = value
            else:
                st.warn("settings.target_name", "unsupported: target_name must be a non-empty string")
        elif key == "threads":
            st.warn("settings.threads", OUT_THREADS)
        else:
            st.warn(f"settings.{key}", OUT_CATCHALL)


def _extract_flags(tokens: list[str], step: str, st: _State) -> None:
    """Extract selection/target flags from one dbt command's arguments."""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("--select", "-s"):
            values: list[str] = []
            j = i + 1
            while j < len(tokens) and not tokens[j].startswith("-"):
                values.append(tokens[j])
                j += 1
            if values:
                st.select = " ".join(values)
            else:
                st.warn("execute_steps", f"malformed: {tok} has no value in {step!r}")
            i = j
            continue
        if tok.startswith("--select="):
            value = tok.partition("=")[2]
            if value:
                st.select = value
            else:
                st.warn("execute_steps", f"malformed: --select has no value in {step!r}")
            i += 1
            continue
        if tok == "--target":
            if i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
                st.cmd_target = tokens[i + 1]
                i += 2
            else:
                st.warn("execute_steps", f"malformed: --target has no value in {step!r}")
                i += 1
            continue
        if tok.startswith("--target="):
            value = tok.partition("=")[2]
            if value:
                st.cmd_target = value
            else:
                st.warn("execute_steps", f"malformed: --target has no value in {step!r}")
            i += 1
            continue
        if tok == "--full-refresh":
            st.full_refresh = True
        i += 1


def _h_execute_steps(job: dict, st: _State) -> None:
    steps = job.get("execute_steps")
    if steps is None:
        return
    if not isinstance(steps, list):
        st.warn("execute_steps", OUT_CATCHALL)
        return
    for step in steps:
        if not isinstance(step, str) or not step.strip():
            st.warn("execute_steps", f"unsupported: non-string command {step!r} is not imported")
            continue
        try:
            tokens = shlex.split(step)
        except ValueError as e:
            st.warn("execute_steps", f"unparseable: {step!r} ({e})")
            continue
        if not tokens:
            st.warn("execute_steps", f"unsupported: empty command in {step!r}")
            continue
        if tokens[0] != "dbt":
            st.warn("execute_steps", f"unsupported: custom command {step!r} is not imported")
            continue
        sub = tokens[1] if len(tokens) > 1 else ""
        if sub in ("deps", "parse"):
            st.warn("execute_steps", f"note: {step!r} is ignored (informational dbt command)")
            continue
        if sub not in ("build", "run", "compile"):
            st.warn("execute_steps", f"unsupported: dbt command {step!r} is not imported")
            continue
        if st.mapped_command:
            st.warn("execute_steps", f"unsupported: {step!r} is not imported (a dbt command was already mapped)")
            continue
        st.mapped_command = True
        _extract_flags(tokens[2:], step, st)
    # --target vs settings.target_name: the command flag wins, disagreement warns (D4).
    if (
        st.cmd_target is not None
        and st.settings_target is not None
        and st.cmd_target != st.settings_target
    ):
        st.warn(
            "settings.target_name",
            f"conflict: --target {st.cmd_target!r} (execute_steps) wins over target_name {st.settings_target!r}",
        )


def _h_generate_docs(job: dict, st: _State) -> None:
    if job.get("generate_docs"):
        st.docs = True


def _h_run_compare_changes(job: dict, st: _State) -> None:
    if job.get("run_compare_changes"):
        st.defer = True
        st.warn_compare()


def _h_deferring(job: dict, st: _State) -> None:
    if job.get("deferring_job_definition_id") or job.get("deferring_environment_id"):
        st.defer = True
        st.warn_compare()


def _h_compare_flags(_job: dict, _st: _State) -> None:
    """compare_changes_flags is consumed by the defer handlers; the warning
    naming it fires there, so presence alone must not warn twice."""


def _h_description(job: dict, st: _State) -> None:
    if job.get("description"):
        st.warn("description", OUT_DESC)


def _h_environment_id(job: dict, st: _State) -> None:
    if job.get("environment_id") is not None:
        st.warn("environment_id", OUT_ENVREF)


def _h_execution(job: dict, st: _State) -> None:
    if job.get("execution"):
        st.warn("execution", OUT_EXEC)


def _h_notifications(job: dict, st: _State) -> None:
    if job.get("notifications"):
        st.warn("notifications", OUT_NOTIF)


def _h_run_lint(job: dict, st: _State) -> None:
    if "run_lint" in job:
        st.warn("run_lint", OUT_RUNLINT)


# Ordered registry (D2): walk order within a job defines warning order (D5).
REGISTRY: list[tuple[str, Callable[[dict, _State], None]]] = [
    ("schedule", _h_schedule),
    ("triggers", _h_triggers),
    ("settings", _h_settings),
    ("execute_steps", _h_execute_steps),
    ("generate_docs", _h_generate_docs),
    ("run_compare_changes", _h_run_compare_changes),
    ("deferring_job_definition_id", _h_deferring),
    ("deferring_environment_id", _h_deferring),
    ("compare_changes_flags", _h_compare_flags),
    ("description", _h_description),
    ("environment_id", _h_environment_id),
    ("execution", _h_execution),
    ("notifications", _h_notifications),
    ("run_lint", _h_run_lint),
]

# Attributes consumed by the entry point (map_jobs) itself, so the catch-all
# never sees them either.
_ENTRY_POINT_ATTRS = frozenset({"name", "state"})
_CONSUMED = frozenset(attr for attr, _ in REGISTRY) | IGNORED_METADATA | _ENTRY_POINT_ATTRS

# Code mirror of the spec's mapping table (specs/migration/spec.md);
# attribute_classes() exposes these for coverage tests.
MAPPED_ATTRIBUTES = [
    "name",
    "state",
    "schedule",
    "schedule.cron",
    "schedule.days",
    "triggers",
    "triggers.schedule",
    "settings",
    "settings.target_name",
    "execute_steps",
    "generate_docs",
    "run_compare_changes",
    "deferring_job_definition_id",
    "deferring_environment_id",
]
WARNED_ATTRIBUTES = [
    "settings.threads",
    "triggers.*",
    "schedule.timezone",
    "description",
    "environment_id",
    "execution",
    "notifications",
    "run_lint",
    "compare_changes_flags",
]


def _map_one(job: dict) -> tuple[dict, list[tuple[str, str, str]]]:
    """Map a single (non-deleted) job: ordered output dict + warnings."""
    st = _State(name=job["name"])
    for _attr, handler in REGISTRY:
        handler(job, st)
    for key in job:  # input order; registry-unknown keys warn, never emit
        if key not in _CONSUMED:
            st.warn(key, OUT_CATCHALL)
    # D7: prod-target handling lives here in the mapper, not a post-pass.
    target = st.cmd_target if st.cmd_target is not None else st.settings_target
    if target == "prod":
        st.apply = True
        st.warn("apply", OUT_PROD)
        if st.select is not None:
            st.warn("select", OUT_DROP_SELECT)
            st.select = None
    out: dict = {"name": st.name}
    if st.schedule is not None:
        out["schedule"] = st.schedule
    if st.select is not None:
        out["select"] = st.select
    if target is not None and target != "dev":
        out["target"] = target  # 'dev' is the jobspec default; omit it (D4)
    if st.full_refresh:
        out["full_refresh"] = True
    if st.defer:
        out["defer"] = True
    if st.docs:
        out["docs_refresh"] = True
    if st.apply:
        out["apply"] = True
    return out, st.warnings
