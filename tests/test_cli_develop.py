"""CLI tests for `offtake develop compile|preview` (add-develop-preview task group 4):
thin HTTP caller, endpoint precedence, verbatim stdout, and the 0/1/2 exit contract."""

from __future__ import annotations

import argparse
import json
import subprocess
import urllib.error
from typing import Any, Self

import pytest

from offtake import cli, cli_develop, profiles, proxy

API_URL_ENV = "OFFTAKE_API_URL"


@pytest.fixture(autouse=True)
def _clean_stack_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ambient endpoint, token, dev identity, or proxy socket: state must be per-test."""
    monkeypatch.delenv(proxy.ENDPOINT_ENV, raising=False)
    monkeypatch.delenv(cli.TOKEN_ENV, raising=False)
    monkeypatch.delenv(API_URL_ENV, raising=False)
    monkeypatch.delenv(profiles.DEV_USER_ENV, raising=False)
    monkeypatch.setattr(proxy, "probe", lambda *a, **k: False)


def _stub_post(
    monkeypatch: pytest.MonkeyPatch, status: int = 200, body: bytes = b'{"ok": true}'
) -> list[tuple[str, bytes]]:
    """Replace the raw POST helper; return the call log [(url, data), ...]."""
    calls: list[tuple[str, bytes]] = []

    def fake_post(url: str, data: bytes, timeout: float | None = None) -> tuple[int, bytes]:
        calls.append((url, data))
        return status, body

    monkeypatch.setattr(cli_develop, "_post_raw", fake_post)
    return calls


# --- 0/1/2 exit contract + verbatim stdout ----------------------------------


def test_compile_ok_true_exits_0_and_prints_body_verbatim(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://stack:8080")
    body = json.dumps({"ok": True, "select": "my_model", "compiled_sql": "select 1"}).encode()
    calls = _stub_post(monkeypatch, 200, body)
    assert cli.main(["develop", "compile", "--select", "my_model"]) == cli.EXIT_OK
    assert capsys.readouterr().out == body.decode() + "\n"  # verbatim, one trailing newline
    assert calls == [("http://stack:8080/api/develop/compile", b'{"select": "my_model"}')]


def test_compile_ok_false_exits_1_and_prints_body_verbatim(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://stack:8080")
    body = json.dumps(
        {"ok": False, "select": "my_model", "errors": [{"node": "my_model", "message": "bad ref"}]}
    ).encode()
    _stub_post(monkeypatch, 200, body)
    assert cli.main(["develop", "compile", "--select", "my_model"]) == cli.EXIT_DBT_FAIL
    assert capsys.readouterr().out == body.decode() + "\n"


def test_error_envelope_exits_2_and_relays_body(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://stack:8080")
    body = b'{"error":{"code":"not_found","message":"unknown node"}}'
    _stub_post(monkeypatch, 404, body)
    assert cli.main(["develop", "compile", "--select", "nope"]) == cli.EXIT_CONFIG
    assert capsys.readouterr().out == body.decode() + "\n"


def test_timeout_envelope_exits_2(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://stack:8080")
    _stub_post(monkeypatch, 504, b'{"error":{"code":"execution_timeout","message":"took too long"}}')
    assert cli.main(["develop", "preview", "--select", "my_model"]) == cli.EXIT_CONFIG


def test_non_json_2xx_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://stack:8080")
    body = b"<html>gateway</html>"
    _stub_post(monkeypatch, 200, body)
    assert cli.main(["develop", "compile", "--select", "my_model"]) == cli.EXIT_CONFIG
    assert capsys.readouterr().out == body.decode() + "\n"


# --- no endpoint: configuration problem on stderr ---------------------------


@pytest.mark.parametrize("route", ["compile", "preview"])
def test_no_endpoint_exits_2_with_message_on_stderr(
    route: str, capfd: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["develop", route, "--select", "my_model"])
    assert rc == cli.EXIT_CONFIG
    captured = capfd.readouterr()
    assert "no stack endpoint resolved" in captured.err
    assert captured.out == ""  # nothing on stdout without a stack


# --- endpoint precedence: flag > env ----------------------------------------


def test_endpoint_flag_beats_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://env-stack:8080")
    calls = _stub_post(monkeypatch)
    rc = cli.main(
        ["develop", "preview", "--select", "my_model", "--endpoint", "http://flag-stack:8080"]
    )
    assert rc == cli.EXIT_OK
    assert calls[0][0] == "http://flag-stack:8080/api/develop/preview"


def test_env_endpoint_used_when_no_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://env-stack:8080")
    calls = _stub_post(monkeypatch)
    assert cli.main(["develop", "compile", "--select", "my_model"]) == cli.EXIT_OK
    assert calls[0][0] == "http://env-stack:8080/api/develop/compile"


# --- preview body shape -----------------------------------------------------


def test_preview_omits_limit_when_not_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://stack:8080")
    calls = _stub_post(monkeypatch)
    assert cli.main(["develop", "preview", "--select", "my_model"]) == cli.EXIT_OK
    assert json.loads(calls[0][1]) == {"select": "my_model"}


def test_preview_sends_limit_when_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(proxy.ENDPOINT_ENV, "http://stack:8080")
    calls = _stub_post(monkeypatch)
    assert cli.main(["develop", "preview", "--select", "my_model", "--limit", "10"]) == cli.EXIT_OK
    assert json.loads(calls[0][1]) == {"select": "my_model", "limit": 10}


def test_limit_must_be_an_int() -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["develop", "preview", "--select", "m", "--limit", "ten"])
    assert raised.value.code == 2  # argparse usage error


# --- transport failure ------------------------------------------------------


def test_urlopen_failure_exits_2_with_stderr_message(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    def unreachable(request: Any, timeout: float | None = None) -> Any:
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(cli_develop.urllib.request, "urlopen", unreachable)
    rc = cli.main(["develop", "compile", "--select", "my_model", "--endpoint", "http://stack:8080"])
    assert rc == cli.EXIT_CONFIG
    err = capfd.readouterr().err
    assert "POST http://stack:8080/api/develop/compile failed" in err
    assert "connection refused" in err


# --- auth headers: bearer identity, never warehouse credentials -------------


def test_bearer_token_is_the_authorization_header(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(cli.TOKEN_ENV, "sek-ret-token")
    seen: dict[str, str] = {}

    class _FakeResponse:
        status = 200

        def read(self) -> bytes:
            return b'{"ok": true}'

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

    def fake_urlopen(request: Any, timeout: float | None = None) -> _FakeResponse:
        seen.update({k.lower(): v for k, v in request.header_items()})
        return _FakeResponse()

    monkeypatch.setattr(cli_develop.urllib.request, "urlopen", fake_urlopen)
    rc = cli.main(["develop", "compile", "--select", "my_model", "--endpoint", "http://stack:8080"])
    assert rc == cli.EXIT_OK
    assert seen.get("authorization") == "Bearer sek-ret-token"
    assert seen.get("content-type") == "application/json"
    assert not any("warehouse" in key for key in seen)


# --- no local dbt: the group only ever builds an HTTP request ---------------


def test_no_local_dbt_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the develop CLI must never spawn a local process")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr("offtake.cli_core._run_dbt", boom)
    monkeypatch.setattr("offtake.cli._run_dbt", boom)
    calls = _stub_post(monkeypatch, 200, b'{"ok": true}')

    endpoint = ["--endpoint", "http://stack:8080"]
    assert cli.main(["develop", "compile", "--select", "my_model", *endpoint]) == cli.EXIT_OK
    assert cli.main(["develop", "preview", "--select", "my_model", "--limit", "5", *endpoint]) == cli.EXIT_OK

    assert len(calls) == 2
    for url, data in calls:
        assert b"dbt" not in data  # only the documented JSON body is ever built
        assert b"dbt" not in url.encode()


# --- parser surface ---------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "needles"),
    [
        (["develop", "--help"], ["compile", "preview"]),
        (["develop", "compile", "--help"], ["--select", "--endpoint"]),
        (["develop", "preview", "--help"], ["--select", "--limit", "--endpoint"]),
    ],
)
def test_help_parses_and_documents_the_surface(
    argv: list[str], needles: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    assert raised.value.code == 0
    out = capsys.readouterr().out
    for needle in needles:
        assert needle in out


def test_select_is_required() -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["develop", "compile"])
    assert raised.value.code == 2  # argparse usage error


def test_parsed_defaults_route_to_the_command_functions() -> None:
    args = cli.build_parser().parse_args(["develop", "compile", "--select", "m"])
    assert isinstance(args, argparse.Namespace)
    assert args.func is cli.cmd_develop_compile
    args = cli.build_parser().parse_args(["develop", "preview", "--select", "m", "--limit", "3"])
    assert args.func is cli.cmd_develop_preview
    assert args.endpoint is None
    assert args.limit == 3
