"""`offtake dev login` flow (add-dev-proxy task 4.2) against a scripted stub stack.

The injected ``http`` callable stands in for the transport cli.py provides
in production, so these tests exercise the whole flow — create, browser
origin, poll, persistence — with no network.
"""

from __future__ import annotations

import getpass
import json
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from offtake import deviceauth, devlogin, devstate

ENDPOINT = "http://stack.test"
APPROVAL_PATH = "/devices/approve?request=r1"
SUBJECT = "alice@example.com"

Http = Callable[..., tuple[int, Any]]


@pytest.fixture()
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "dev"
    monkeypatch.setenv(deviceauth.DEV_STATE_DIR_ENV, str(path))
    monkeypatch.delenv("OFFTAKE_UPSTREAM", raising=False)
    return path


def scripted_http(
    *,
    create: tuple[int, Any] = (200, {"request_id": "r1", "approval_url": APPROVAL_PATH}),
    create_error: Exception | None = None,
    polls: list[tuple[int, Any]] | None = None,
) -> tuple[Http, list[tuple[str, str, Any]]]:
    """A recording ``http`` callable: one create answer, then a poll queue
    whose last entry repeats forever (sticky pending for timeout tests)."""
    calls: list[tuple[str, str, Any]] = []
    queue = list(polls if polls is not None else [(200, {"status": "pending"})])

    def http(method: str, url: str, payload: Any = None) -> tuple[int, Any]:
        calls.append((method, url, payload))
        if method == "POST":
            if create_error is not None:
                raise create_error
            return create
        return queue.pop(0) if len(queue) > 1 else queue[0]

    return http, calls


def run(
    http: Http,
    open_url: Callable[[str], Any] | None = None,
    **kwargs: Any,
) -> int:
    defaults: dict[str, Any] = {"poll_interval": 0.01, "timeout": 5.0}
    defaults.update(kwargs)
    return devlogin.run_login(ENDPOINT, http=http, open_url=open_url or (lambda _url: True), **defaults)


def read_identity(state_dir: Path) -> dict[str, Any]:
    return json.loads((state_dir / devstate.IDENTITY_FILE_NAME).read_text(encoding="utf-8"))


def test_approval_success_persists_identity_and_opens_the_browser(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[str] = []
    http, calls = scripted_http(
        polls=[(200, {"status": "pending"}), (200, {"status": "approved", "subject": SUBJECT})]
    )
    rc = run(http, opened.append)
    assert rc == devlogin.LOGIN_OK == 0

    device = json.loads((state_dir / devstate.DEVICE_FILE_NAME).read_text(encoding="utf-8"))
    record = read_identity(state_dir)
    assert record == {
        "device_id": device["device_id"],
        "subject": SUBJECT,
        "endpoint": ENDPOINT,
        "public_key": device["public_key"],
    }

    assert opened == [f"{ENDPOINT}{APPROVAL_PATH}"]
    method, url, payload = calls[0]
    assert (method, url) == ("POST", f"{ENDPOINT}/api/auth/device-requests")
    assert payload == {
        "device_id": device["device_id"],
        "public_key": device["public_key"],
        "label": f"{getpass.getuser()}@{socket.gethostname()}",
    }
    err = capsys.readouterr().err
    assert f"offtake: approve this device in your browser: {ENDPOINT}{APPROVAL_PATH}" in err
    assert f"offtake: logged in as {SUBJECT}" in err


def test_label_override_is_sent(state_dir: Path) -> None:
    http, calls = scripted_http(polls=[(200, {"status": "approved", "subject": SUBJECT})])
    rc = run(http, label="alice@laptop")
    assert rc == devlogin.LOGIN_OK
    assert calls[0][2]["label"] == "alice@laptop"


def test_denial_exits_2_without_identity(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    http, _ = scripted_http(polls=[(200, {"status": "denied"})])
    assert run(http) == devlogin.LOGIN_FAILED == 2
    assert not (state_dir / devstate.IDENTITY_FILE_NAME).exists()
    assert "offtake: device approval denied" in capsys.readouterr().err


def test_expired_status_exits_2(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    http, _ = scripted_http(polls=[(200, {"status": "expired"})])
    assert run(http) == 2
    assert "device request expired before approval" in capsys.readouterr().err


def test_poll_404_is_treated_as_expired(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    http, _ = scripted_http(polls=[(404, {"error": {"code": "not_found", "message": "gone"}})])
    assert run(http) == 2
    assert "device request expired before approval" in capsys.readouterr().err


def test_pending_forever_times_out_exiting_2(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    http, _ = scripted_http(polls=[(200, {"status": "pending"})])
    assert run(http, timeout=0.05) == 2
    assert "device request expired before approval" in capsys.readouterr().err
    assert not (state_dir / devstate.IDENTITY_FILE_NAME).exists()


def test_unreachable_stack_on_create_exits_2(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    http, _ = scripted_http(create_error=OSError("connection refused"))
    assert run(http) == 2
    assert f"offtake: {ENDPOINT} unreachable: connection refused" in capsys.readouterr().err


def test_non_2xx_create_exits_2_with_the_envelope_message(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    http, _ = scripted_http(create=(429, {"error": {"code": "throttled", "message": "slow down"}}))
    assert run(http) == 2
    assert "offtake: could not create a device request: HTTP 429: slow down" in capsys.readouterr().err


def test_create_response_without_fields_exits_2(state_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    http, _ = scripted_http(create=(200, {"request_id": "r1"}))
    assert run(http) == 2
    assert "could not create a device request" in capsys.readouterr().err


def test_open_url_failure_still_polls_to_success(state_dir: Path) -> None:
    http, _ = scripted_http(polls=[(200, {"status": "approved", "subject": SUBJECT})])

    def boom(_url: str) -> bool:
        raise OSError("no browser")

    assert run(http, boom) == 0
    assert read_identity(state_dir)["subject"] == SUBJECT


def test_unix_endpoint_uses_configured_upstream_origin(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OFFTAKE_UPSTREAM", "http://upstream.internal:9090/")
    endpoint = "unix://%2Ftmp%2Fsock"
    opened: list[str] = []
    http, _ = scripted_http(polls=[(200, {"status": "approved", "subject": SUBJECT})])
    rc = devlogin.run_login(endpoint, http=http, open_url=opened.append, poll_interval=0.01, timeout=5.0)
    assert rc == 0
    assert opened == [f"http://upstream.internal:9090{APPROVAL_PATH}"]
    assert read_identity(state_dir)["endpoint"] == endpoint  # as given, not the browser origin


def test_unix_endpoint_falls_back_to_the_default_upstream_origin(
    state_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    endpoint = "unix://%2Ftmp%2Fsock"
    opened: list[str] = []
    http, _ = scripted_http(polls=[(200, {"status": "approved", "subject": SUBJECT})])
    rc = devlogin.run_login(endpoint, http=http, open_url=opened.append, poll_interval=0.01, timeout=5.0)
    assert rc == 0
    assert opened == [f"http://localhost:8080{APPROVAL_PATH}"]
    assert (
        f"offtake: approve this device in your browser: http://localhost:8080{APPROVAL_PATH}"
        in capsys.readouterr().err
    )
