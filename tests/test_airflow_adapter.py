"""Unit tests for the Airflow adapter and the pure spec→DAG render functions.

No network, no Airflow install: HTTP goes through a mocked urlopen and the
render functions only produce plain data.
"""

import base64
import json
import logging
import urllib.request
from pathlib import Path

import pytest

from offtake import alerts
from offtake.jobspec import Job, JobSpec, JobSpecError
from offtake.orchestrators import OrchestratorAdapter
from offtake.orchestrators.airflow import (
    AIRFLOW_BASE_URL_ENV,
    API_PASSWORD_ENV,
    API_USER_ENV,
    DAG_START_DATE,
    JOB_RETRIES_ENV,
    AirflowAdapter,
    render_dag,
    report_freshness_results,
)


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


def _install_urlopen(monkeypatch, payload=None, error=None):
    """Record every API request; optionally raise on send."""
    sent = []

    def urlopen(request, timeout=None):
        sent.append(request)
        if error is not None:
            raise error
        return _FakeResponse(payload or {})

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.fixture
def api_env(monkeypatch):
    monkeypatch.setenv(AIRFLOW_BASE_URL_ENV, "http://af.example/airflow")
    monkeypatch.setenv(API_USER_ENV, "svc")
    monkeypatch.setenv(API_PASSWORD_ENV, "s3cret")


# --- trigger ---------------------------------------------------------------


def test_adapter_satisfies_protocol():
    assert isinstance(AirflowAdapter(), OrchestratorAdapter)


def test_trigger_posts_dag_run_and_returns_run_id(api_env, monkeypatch):
    sent = _install_urlopen(
        monkeypatch, payload={"dag_run_id": "nightly__20260101T000000000000"}
    )
    run_id = AirflowAdapter().trigger("nightly", {"select": "tag:x"})

    assert run_id == "nightly__20260101T000000000000"
    request = sent[0]
    assert request.full_url == "http://af.example/airflow/api/v1/dags/nightly/dagRuns"
    assert request.get_method() == "POST"
    body = json.loads(request.data)
    assert body["conf"] == {"select": "tag:x"}
    assert body["dag_run_id"].startswith("nightly__")
    expected = base64.b64encode(b"svc:s3cret").decode()
    assert request.get_header("Authorization") == f"Basic {expected}"


def test_trigger_defaults_to_empty_conf(api_env, monkeypatch):
    sent = _install_urlopen(monkeypatch, payload={"dag_run_id": "on-demand__1"})
    AirflowAdapter().trigger("on-demand")
    assert json.loads(sent[0].data)["conf"] == {}


def test_trigger_uses_default_base_url_when_env_unset(monkeypatch):
    monkeypatch.delenv(AIRFLOW_BASE_URL_ENV, raising=False)
    sent = _install_urlopen(monkeypatch, payload={"dag_run_id": "x__1"})
    AirflowAdapter().trigger("x")
    assert sent[0].full_url.startswith("http://localhost:8080/airflow/api/v1/dags/")


def test_auth_env_read_at_call_time(api_env, monkeypatch):
    sent = _install_urlopen(monkeypatch, payload={"dag_run_id": "x__1"})
    adapter = AirflowAdapter()
    adapter.trigger("x")
    monkeypatch.setenv(API_PASSWORD_ENV, "rotated")
    adapter.trigger("x")
    first, second = (request.get_header("Authorization") for request in sent)
    assert first == f"Basic {base64.b64encode(b'svc:s3cret').decode()}"
    assert second == f"Basic {base64.b64encode(b'svc:rotated').decode()}"


# --- status ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("queued", "queued"),
        ("running", "running"),
        ("success", "success"),
        ("failed", "failed"),
    ],
)
def test_status_maps_airflow_states(api_env, monkeypatch, state, expected):
    sent = _install_urlopen(monkeypatch, payload={"state": state})
    run_id = "nightly__20260101T000000000000"

    assert AirflowAdapter().status(run_id) == expected
    request = sent[0]
    assert (
        request.full_url
        == "http://af.example/airflow/api/v1/dags/nightly/dagRuns/"
        "nightly__20260101T000000000000"
    )
    assert request.get_method() == "GET"


def test_status_rejects_run_ids_without_an_embedded_job(api_env, monkeypatch):
    _install_urlopen(monkeypatch, payload={"state": "success"})
    with pytest.raises(ValueError, match="does not embed a job name"):
        AirflowAdapter().status("5d6e7f80-2026-4101-9000-000000000000")


# --- validate --------------------------------------------------------------


def _spec(*jobs, version=1, project="proj"):
    return JobSpec(version=version, project=project, jobs=list(jobs))


def test_validate_accepts_well_formed_spec():
    spec = _spec(Job(name="nightly", schedule="0 3 * * *"), Job(name="on-demand"))
    assert AirflowAdapter().validate(spec) == []


def test_validate_reports_duplicate_job_name():
    spec = _spec(Job(name="nightly"), Job(name="nightly"))
    problems = AirflowAdapter().validate(spec)
    assert problems == ["duplicate job name: 'nightly'"]


def test_validate_reports_every_problem_found():
    spec = _spec(Job(name="daily", schedule="* * *"), Job(name="daily"), version=2)
    problems = AirflowAdapter().validate(spec)
    assert any("unsupported job spec version" in p for p in problems)
    assert any("5-field cron" in p for p in problems)
    assert any("duplicate job name: 'daily'" in p for p in problems)
    assert len(problems) == 3


def test_validate_rejects_empty_jobs_and_missing_project():
    assert AirflowAdapter().validate(_spec()) == ["'jobs' must be a non-empty list"]
    problems = AirflowAdapter().validate(_spec(Job(name="n"), project=""))
    assert "'project' is required and must be a non-empty string" in problems


# --- deploy (validate + reconcile, no state change, D1) --------------------


def test_deploy_valid_spec_touches_no_orchestrator_state(api_env, monkeypatch):
    sent = _install_urlopen(monkeypatch, payload={})
    spec = _spec(Job(name="nightly", schedule="0 3 * * *"))

    AirflowAdapter().deploy(Path("/workspace/project"), spec)

    assert sent == []  # discovery at re-parse: deploy writes/POSTs nothing


def test_deploy_invalid_spec_fails_before_any_state_change(api_env, monkeypatch):
    sent = _install_urlopen(monkeypatch, payload={})
    spec = _spec(Job(name="nightly"), Job(name="nightly"))

    with pytest.raises(JobSpecError, match="duplicate job name: 'nightly'"):
        AirflowAdapter().deploy(Path("/workspace/project"), spec)
    assert sent == []


# --- render: default_args, schedule, commands ------------------------------


def test_render_retries_default_and_env_override(monkeypatch):
    monkeypatch.delenv(JOB_RETRIES_ENV, raising=False)
    assert render_dag(Job(name="n"), "p").default_args["retries"] == 1
    monkeypatch.setenv(JOB_RETRIES_ENV, "3")
    assert render_dag(Job(name="n"), "p").default_args["retries"] == 3


def test_render_schedule_or_manual_only():
    assert render_dag(Job(name="n", schedule="0 3 * * *"), "p").schedule == "0 3 * * *"
    assert render_dag(Job(name="n"), "p").schedule is None


def test_render_sets_static_start_date_and_disables_catchup():
    # Regression: build_dag used to omit start_date, which Airflow rejects at
    # import time (zero DAGs registered). The kwargs live in the pure layer.
    definition = render_dag(Job(name="n", schedule="0 3 * * *"), "p")
    assert definition.start_date == DAG_START_DATE
    assert definition.catchup is False


def test_render_alert_email_parsed_into_default_args(monkeypatch):
    monkeypatch.setenv(
        alerts.ALERT_EMAIL_ENV, " oncall@example.com , sre@example.com,"
    )
    default_args = render_dag(Job(name="n"), "p").default_args
    assert default_args["email"] == ["oncall@example.com", "sre@example.com"]


def test_render_no_email_key_when_env_unset_or_empty(monkeypatch):
    monkeypatch.delenv(alerts.ALERT_EMAIL_ENV, raising=False)
    assert "email" not in render_dag(Job(name="n"), "p").default_args
    monkeypatch.setenv(alerts.ALERT_EMAIL_ENV, "")  # compose sets "" when absent
    assert "email" not in render_dag(Job(name="n"), "p").default_args


def test_render_build_command_carries_the_jobs_own_arguments():
    job = Job(name="nightly", select="tag:daily", full_refresh=True, target="prod")
    command = render_dag(job, "/workspace/project").tasks[0].bash_command
    assert command is not None

    assert command.startswith("dbt build ")
    assert "--write-catalog" in command
    assert "--project-dir /workspace/project" in command
    assert "--profiles-dir /workspace/project" in command
    assert "--select tag:daily" in command
    assert "--full-refresh" in command
    assert "--target prod" in command
    assert "--defer" not in command


def test_render_reads_profiles_dir_env_at_render_time(tmp_path, monkeypatch):
    monkeypatch.setenv("OFFTAKE_PROFILES_DIR", str(tmp_path))
    command = render_dag(Job(name="n"), "/workspace/project").tasks[0].bash_command
    assert command is not None
    assert f"--profiles-dir {tmp_path}" in command


def test_render_defer_passes_state_when_manifest_available(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    (state / "manifest.json").write_text("{}")
    monkeypatch.setenv("OFFTAKE_STATE_DIR", str(state))

    command = render_dag(Job(name="n", defer=True), "p").tasks[0].bash_command

    assert command is not None
    record, build = command.split(" ; ", 1)
    # state-aware build: the selection is recorded with the build's own state
    assert record.startswith("offtake selection record ")
    assert str(state) in record.split()
    assert build.startswith("dbt build ")
    assert "--defer" in build.split()
    assert str(state) in build.split()


def test_render_defer_degrades_without_manifest(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("OFFTAKE_STATE_DIR", str(tmp_path / "not-pushed"))

    command = render_dag(Job(name="n", defer=True), "p").tasks[0].bash_command

    assert command is not None
    assert "--defer" not in command.split()
    assert "selection record" not in command  # no state -> nothing to record
    messages = [r.getMessage() for r in _warnings(caplog)]
    assert any("building without --defer" in m for m in messages)
    assert any("job 'n'" in m for m in messages)  # the warning names the job


# --- render: failure callback + freshness path (4.1) -----------------------


def test_failure_callback_attached_to_every_task_by_default():
    definition = render_dag(Job(name="n", freshness=True, docs_refresh=True), "p")
    assert all(t.on_failure_callback is alerts.failure_callback for t in definition.tasks)


def test_freshness_tasks_present_only_when_opted_in():
    plain = render_dag(Job(name="n"), "p")
    assert [t.task_id for t in plain.tasks] == ["build", "snapshot_run"]

    definition = render_dag(Job(name="n", freshness=True), "p")
    assert [t.task_id for t in definition.tasks] == [
        "build",
        "freshness",
        "freshness_report",
        "snapshot_run",
    ]
    build, freshness, report, _ = definition.tasks
    assert build.bash_command is not None
    assert freshness.bash_command is not None
    assert "dbt build" in build.bash_command
    assert "dbt freshness" in freshness.bash_command
    assert "--target dev" in freshness.bash_command
    assert freshness.upstream == ("build",)  # only after a successful build
    assert report.upstream == ("freshness",)
    assert report.bash_command is None
    assert callable(report.python_callable)


def test_freshness_report_step_survives_a_missing_results_file(tmp_path, caplog):
    definition = render_dag(
        Job(name="nightly", freshness=True), tmp_path  # no target/freshness.json
    )
    report = definition.tasks[-2]  # snapshot_run is always last

    assert report.python_callable is not None
    report.python_callable(run_id="nightly__1")  # must not raise

    assert any("freshness results unreadable" in r.getMessage() for r in _warnings(caplog))


# --- render: docs_refresh path (4.2) ---------------------------------------


def test_docs_refresh_absent_by_default():
    definition = render_dag(Job(name="n", freshness=True), "p")
    assert not any(t.task_id == "docs_refresh" for t in definition.tasks)


def test_docs_refresh_is_final_all_success_task():
    definition = render_dag(Job(name="n", docs_refresh=True, freshness=True), "p")
    docs = definition.tasks[-2]  # snapshot_run is always last

    assert docs.task_id == "docs_refresh"
    assert docs.trigger_rule == "all_success"
    assert docs.upstream == ("freshness_report",)  # never after a failed run
    assert docs.bash_command is not None
    assert docs.bash_command.startswith("offtake docs build ")
    assert "--project p" in docs.bash_command
    assert "--target dev" in docs.bash_command

    plain = render_dag(Job(name="n", docs_refresh=True), "p")
    assert plain.tasks[-2].upstream == ("build",)  # docs_refresh, pre-snapshot


# --- freshness results parsing (warn / error / absent) ---------------------


def _write_results(tmp_path, payload):
    target = tmp_path / "target"
    target.mkdir(exist_ok=True)
    path = target / "freshness.json"
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload))
    return path


def test_warn_results_send_one_warning(tmp_path, monkeypatch):
    # Capitalized statuses exactly as dbt-oss 2.0.15 writes them (jq-confirmed).
    path = _write_results(
        tmp_path,
        [
            {"name": "raw.orders", "status": "Warn"},
            {"name": "raw.customers", "status": "Warn"},
            {"name": "raw.events", "status": "Pass"},
        ],
    )
    sent = []
    monkeypatch.setattr(
        alerts, "notify_warning", lambda *args, **kwargs: sent.append(args)
    )

    report_freshness_results(path, "nightly", "nightly__1")

    assert sent == [
        ("nightly", "nightly__1", "freshness warning: raw.orders, raw.customers")
    ]


def test_status_comparison_is_case_insensitive(tmp_path, monkeypatch):
    path = _write_results(tmp_path, [{"name": "raw.orders", "status": "wArN"}])
    sent = []
    monkeypatch.setattr(
        alerts, "notify_warning", lambda *args, **kwargs: sent.append(args)
    )

    report_freshness_results(path, "n", "r")

    assert [args[2] for args in sent] == ["freshness warning: raw.orders"]


def test_error_results_fail_the_report_task(tmp_path, monkeypatch):
    path = _write_results(
        tmp_path, [{"name": "raw.orders", "status": "Error"}, {"name": "x", "status": "Warn"}]
    )
    sent = []
    monkeypatch.setattr(
        alerts, "notify_warning", lambda *args, **kwargs: sent.append(args)
    )

    with pytest.raises(RuntimeError, match="freshness error-level results: raw.orders"):
        report_freshness_results(path, "nightly", "nightly__1")
    assert sent == []  # the failure alert (not a warning) carries this outcome


def test_absent_results_file_logs_and_continues(tmp_path, caplog):
    report_freshness_results(tmp_path / "target" / "freshness.json", "n", "r")
    assert any("freshness results unreadable" in r.getMessage() for r in _warnings(caplog))


def test_malformed_results_file_logs_and_continues(tmp_path, caplog):
    path = _write_results(tmp_path, "{not json")
    report_freshness_results(path, "n", "r")
    assert any("freshness results unreadable" in r.getMessage() for r in _warnings(caplog))


def test_unexpected_results_shape_logs_and_continues(tmp_path, caplog):
    path = _write_results(tmp_path, {"weird": True})
    report_freshness_results(path, "n", "r")
    assert any("unexpected freshness results shape" in r.getMessage() for r in _warnings(caplog))
