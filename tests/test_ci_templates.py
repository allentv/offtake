"""Template-conformance tests for the CI reference wrappers (change tasks 6.1–6.3).

The GitHub Actions composite (``pipelines/github-actions/offtake-ci/action.yml``)
and the Buildkite sketch in ``docs/ci.md`` are copyable templates over the CLI
contract: every ``--flag`` they invoke must exist in the implemented CLI's
``--help``, their YAML must parse, and the documented wrapper checklist must
keep the six points (a–f) from the ``ci`` spec.
"""

import contextlib
import io
import re
from pathlib import Path

import pytest
import yaml

from offtake.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
ACTION_YML = ROOT / "pipelines" / "github-actions" / "offtake-ci" / "action.yml"
DOCS_CI = ROOT / "docs" / "ci.md"

# Flags of other CLIs the templates shell out to (gh pr comment) — outside
# the offtake CLI contract, so exempt from the flag-membership check.
NON_OFFTAKE_FLAGS = {"--body-file"}

_LONG_FLAG = re.compile(r"--[a-z][a-z0-9-]*")

# Each checklist point (specs/ci/spec.md, "A conforming wrapper satisfies
# the six-point checklist") must keep its distinguishing keywords in docs/ci.md.
CHECKLIST_KEYWORDS = {
    "a": ("--pr",),
    "b": ("0/1/2", "exit 2"),
    "c": ("offtake ci cleanup", "POST /api/events"),
    "d": ("cancellation", "CI-native"),
    "e": ("OFFTAKE_TOKEN",),
    "f": ("--execution", "auto"),
}


def _help_text(*command: str) -> str:
    """``<prog> <command…> --help`` exactly as argparse would print it."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), pytest.raises(SystemExit):
        build_parser().parse_args([*command, "--help"])
    return buf.getvalue()


def _options(*command: str) -> set[str]:
    """The option strings a subparser actually implements."""
    return set(_LONG_FLAG.findall(_help_text(*command)))


def _offtake_invocations(script: str) -> list[tuple[str, set[str]]]:
    """(subcommand, long flags) per ``offtake ci <sub>`` line, continuations joined."""
    joined = script.replace("\\\n", " ")
    found: list[tuple[str, set[str]]] = []
    for line in joined.splitlines():
        match = re.search(r"offtake ci ([a-z]+)\b", line)
        if match:
            found.append((match.group(1), set(_LONG_FLAG.findall(line))))
    return found


def _section(text: str, heading: str) -> str:
    """Body of a markdown section, cut at the next heading of equal/higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    start = text.index(heading)
    body = text[start + len(heading) :]
    stop = re.search(rf"\n#{{1,{level}}} ", body)
    return body if stop is None else body[: stop.start()]


def test_action_yml_is_a_copyable_composite_template():
    raw = ACTION_YML.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert data["runs"]["using"] == "composite"
    assert set(data["inputs"]) == {"pr", "execution", "project", "api-url", "token", "skip-lint"}
    # Copyable, not importable: no `uses:` steps (the template shells out to
    # the CLI and gh), and the header documents the copy destination.
    for step in data["runs"]["steps"]:
        assert "uses" not in step
    header = raw.partition("\nname:")[0]
    assert ".github/actions/offtake-ci/" in header
    assert "offtake ci cleanup" in header  # PR-close cleanup job, checklist (c)


def test_action_every_flag_exists_in_cli_help():
    raw = ACTION_YML.read_text(encoding="utf-8")
    used = set(_LONG_FLAG.findall(raw)) - NON_OFFTAKE_FLAGS
    allowed = _options("ci", "run") | _options("ci", "report")
    assert used <= allowed, f"flags missing from `ci run|report --help`: {sorted(used - allowed)}"


def test_action_invocations_match_their_subcommand_options():
    data = yaml.safe_load(ACTION_YML.read_text(encoding="utf-8"))
    checked = 0
    for step in data["runs"]["steps"]:
        script = step.get("run")
        if not isinstance(script, str):
            continue
        for subcommand, flags in _offtake_invocations(script):
            checked += 1
            implemented = _options("ci", subcommand)
            assert flags <= implemented, f"`offtake ci {subcommand}`: {sorted(flags - implemented)}"
    assert checked >= 3  # ci run + both report origins (delegated, local)


def test_action_inputs_are_all_wired_into_the_steps():
    data = yaml.safe_load(ACTION_YML.read_text(encoding="utf-8"))
    body = ""
    for step in data["runs"]["steps"]:
        body += step.get("run") or ""
        body += str(step.get("env") or "")
        body += step.get("if") or ""
    for name in data["inputs"]:
        assert f"inputs.{name}" in body, f"input {name} is declared but never referenced"


def test_docs_buildkite_sketch_parses():
    text = DOCS_CI.read_text(encoding="utf-8")
    blocks = [b for b in re.findall(r"```yaml\n(.*?)```", text, re.DOTALL) if "offtake:buildkite-example" in b]
    assert len(blocks) == 1, "exactly one Buildkite sketch, flagged with # offtake:buildkite-example"
    pipeline = yaml.safe_load(blocks[0])
    steps = pipeline["steps"]
    assert len(steps) == 3
    assert steps[0]["label"] == "offtake ci run"
    assert steps[1]["label"] == "offtake ci report"
    assert steps[2]["label"] == "PR comment"
    invocations = _offtake_invocations(blocks[0])
    assert len(invocations) >= 3
    for subcommand, flags in invocations:
        implemented = _options("ci", subcommand)
        assert flags <= implemented, f"`offtake ci {subcommand}`: {sorted(flags - implemented)}"


def test_docs_wrapper_checklist_covers_the_six_points():
    section = _section(DOCS_CI.read_text(encoding="utf-8"), "## Conforming wrapper checklist")
    markers = list(re.finditer(r"(?m)^\(([a-f])\)", section))
    assert [m.group(1) for m in markers] == list("abcdef")
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(section)
        item = section[marker.start() : end]
        for keyword in CHECKLIST_KEYWORDS[marker.group(1)]:
            assert keyword in item, f"checklist ({marker.group(1)}) lost {keyword!r}"


def test_docs_runner_capability_expectation():
    section = _section(DOCS_CI.read_text(encoding="utf-8"), "### Self-hosted runner capability expectation")
    # local: dbt + warehouse + state access
    for keyword in ("local", "dbt", "warehouse", "state"):
        assert keyword in section, keyword
    # delegated: only stack reachability + OFFTAKE_TOKEN
    for keyword in ("delegated", "reach", "stack endpoint", "OFFTAKE_TOKEN"):
        assert keyword in section, keyword


def test_docs_vendor_invisibility_antigoal():
    section = _section(DOCS_CI.read_text(encoding="utf-8"), "### Anti-goal: vendor invisibility")
    for keyword in ("adapter registry", "registration", "per-vendor", "pipeline YAML"):
        assert keyword in section, keyword
