"""Step-log fetch helper unit tests (add-run-log-pane tasks 1.1/1.2).

No network: ``urllib.request.urlopen`` is stubbed. The wire fixture below is
recorded from the reference compose stack (Airflow **2.10.5**, 2027-01-01):

- ``GET /api/v1/dags/{dag}/dagRuns/{run}/taskInstances/{step}/logs/{try}``
  with ``full_content=true`` and ``Accept: application/json`` answers exactly
  ``{"content": <str>, "continuation_token": <str>}``; the token's first
  segment base64-decodes to ``{"end_of_log": true, "log_pos": N}`` and the
  ``content`` string is a **Python repr** of ``[(host, chunk)]`` with escaped
  newlines — the helper must unwrap it or the pane would render ``\\n``.
- ``try_number`` semantics observed: a never-started task instance reports
  ``0`` and the endpoint answers *200* with
  ``[('default_host', 'Error fetching the logs. Try number 0 is invalid.')]``
  (hence the helper's ``try < 1`` guard: no upstream call, ``None``); a
  running first attempt reports ``1`` — matching ``attempt=1.log``, **no
  off-by-one** on 2.10.5 — and a finished task reports ``1``.
"""

import base64
import json
import urllib.error
import urllib.request
from email.message import Message

import pytest

from offtake.orchestrators.airflow import fetch_step_log

AIRFLOW_BASE = "http://af.example/airflow/api/v1"
RECORDED_TOKEN = "eyJlbmRfb2ZfbG9nIjp0cnVlLCJsb2dfcG9zIjo1MjQyfQ.MZ9vJVY2Y3QNyBSwLDOUF9NzYGg"

# Verbatim prefix/suffix of the recorded 5 504-char wire `content` (build step
# of run nightly__20270101T121617402189): a single (host, chunk) tuple whose
# newlines ride the repr escaped as \n.
RECORDED_CONTENT = (
    "[('943f0c23c9c2', \" INFO - ::group::Log message source details\\n"
    "*** Found local files:\\n"
    "***   * /opt/airflow/logs/dag_id=nightly/run_id=nightly__20270101T121617402189"
    "/task_id=build/attempt=1.log\\n"
    " INFO - ::endgroup::\\n"
    "[2027-01-01T12:16:19.909+0000] {taskinstance.py:3901} INFO - 1 downstream tasks "
    'scheduled from follow-on schedule check\\n'
    '[2027-01-01T12:16:19.910+0000] {local_task_job_runner.py:245} INFO - ::endgroup::")]'
)


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return self._body


def _install_urlopen(monkeypatch, body: bytes | None = None, error: Exception | None = None):
    """Record every API request; optionally raise on send."""
    sent = []

    def urlopen(request, timeout=None):
        sent.append(request)
        if error is not None:
            raise error
        return _FakeResponse(body if body is not None else b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


@pytest.fixture
def api_env(monkeypatch):
    monkeypatch.setenv("AIRFLOW_BASE_URL", "http://af.example/airflow")
    monkeypatch.setenv("OFFTAKE_AIRFLOW_API_USER", "svc")
    monkeypatch.setenv("OFFTAKE_AIRFLOW_API_PASSWORD", "s3cret")


def test_url_query_auth_and_accept_headers(api_env, monkeypatch):
    body = json.dumps({"content": "line\n", "continuation_token": RECORDED_TOKEN}).encode()
    sent = _install_urlopen(monkeypatch, body=body)

    text = fetch_step_log("nightly", "nightly__20270101T121617402189", "load.projects.sql", 1)

    assert text == "line\n"
    request = sent[0]
    assert request.get_method() == "GET"
    assert request.full_url == (
        f"{AIRFLOW_BASE}/dags/nightly/dagRuns/nightly__20270101T121617402189"
        "/taskInstances/load.projects.sql/logs/1?full_content=true"
    )
    expected = base64.b64encode(b"svc:s3cret").decode()
    assert request.get_header("Authorization") == f"Basic {expected}"
    assert request.get_header("Accept") == "application/json"


def test_recorded_repr_content_unwraps_to_readable_text(api_env, monkeypatch):
    body = json.dumps(
        {"content": RECORDED_CONTENT, "continuation_token": RECORDED_TOKEN}
    ).encode()
    _install_urlopen(monkeypatch, body=body)

    text = fetch_step_log("nightly", "run", "build", 1)

    assert text is not None
    assert "\n" in text, "real newlines, not the wire's escaped \\n"
    assert text.startswith(" INFO - ::group::Log message source details\n")
    assert "attempt=1.log" in text
    assert text.endswith("INFO - ::endgroup::")


def test_plain_text_body_is_served_verbatim(api_env, monkeypatch):
    _install_urlopen(monkeypatch, body=b"[2027-01-01T12:16:18] INFO - start\n")

    assert fetch_step_log("nightly", "run", "build", 1) == "[2027-01-01T12:16:18] INFO - start\n"


def test_plain_object_content_is_served_verbatim(api_env, monkeypatch):
    body = json.dumps({"content": "already plain\nlines", "continuation_token": "t"}).encode()
    _install_urlopen(monkeypatch, body=body)

    assert fetch_step_log("nightly", "run", "build", 1) == "already plain\nlines"


def test_missing_log_resource_maps_to_none(api_env, monkeypatch):
    error = urllib.error.HTTPError("http://af.example", 404, "Not Found", Message(), None)
    _install_urlopen(monkeypatch, error=error)

    assert fetch_step_log("nightly", "run", "build", 1) is None


def test_never_started_try_number_never_calls_upstream(api_env, monkeypatch):
    sent = _install_urlopen(monkeypatch)

    assert fetch_step_log("nightly", "run", "freshness", 0) is None
    assert sent == []


def test_upstream_server_error_propagates(api_env, monkeypatch):
    error = urllib.error.HTTPError("http://af.example", 500, "boom", Message(), None)
    _install_urlopen(monkeypatch, error=error)

    with pytest.raises(urllib.error.HTTPError):
        fetch_step_log("nightly", "run", "build", 1)


def test_unreachable_upstream_propagates(api_env, monkeypatch):
    _install_urlopen(monkeypatch, error=urllib.error.URLError("connection refused"))

    with pytest.raises(urllib.error.URLError):
        fetch_step_log("nightly", "run", "build", 1)
