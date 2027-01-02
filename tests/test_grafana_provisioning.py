"""Provisioning asset tests for `deploy/grafana/` (add-grafana-opentelemetry-integration, task 2.1).

    Scenario: Documented scrape feeds the dashboards (part 1)
        The scrape job is complete and schema-valid: job name, metrics
        path, admin bearer-token auth, interval, and a target.
    Scenario: Documented provisioning imports the dashboards (part 1)
        The Grafana datasource/provider wiring matches the uid the shipped
        dashboards query and the mount path the provider reads.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

PROVISIONING = Path("deploy/grafana/provisioning")
PROMETHEUS_CONFIG = PROVISIONING / "prometheus" / "prometheus.yml"
DASHBOARDS_DIR = Path("deploy/grafana/dashboards")
DASHBOARD_UID = "offtake-prometheus"


def test_scrape_job_schema_is_complete():
    config = yaml.safe_load(PROMETHEUS_CONFIG.read_text())
    assert config["global"]["scrape_interval"], "a fixed scrape interval is part of the contract"
    job = config["scrape_configs"][0]
    assert job["job_name"] == "offtake-control-plane", "fixed job name (documented contract)"
    assert job["metrics_path"] == "/api/metrics"
    assert job["scheme"] in {"http", "https"}
    auth = job["authorization"]
    assert auth["type"] == "Bearer", "admin machine-identity scrape per observability D4"
    assert auth["credentials_file"], "token must ride a file, never the config"
    targets = job["static_configs"][0]["targets"]
    assert targets, "static_configs must list at least one target"
    assert all(":" in target for target in targets), "targets are host:port"


def test_datasource_and_provider_wire_the_shipped_dashboards():
    datasource = yaml.safe_load((PROVISIONING / "grafana" / "datasources.yml").read_text())["datasources"][0]
    assert datasource["type"] == "prometheus"
    assert datasource["uid"] == DASHBOARD_UID

    provider = yaml.safe_load((PROVISIONING / "grafana" / "dashboards.yml").read_text())["providers"][0]
    assert provider["type"] == "file"
    assert provider["options"]["path"], "provider must point at a dashboards directory"

    # Every panel queries the uid the datasource provisions.
    panels = [
        panel
        for path in sorted(DASHBOARDS_DIR.glob("*.json"))
        for panel in json.loads(path.read_text())["panels"]
    ]
    uids = {panel["datasource"]["uid"] for panel in panels}
    assert uids == {DASHBOARD_UID}, f"dashboard datasource uids drifted: {uids}"


def test_promtool_accepts_the_scrape_config(tmp_path):
    """Schema check with the real validator where available (task 2.1)."""
    if shutil.which("promtool") is None:
        pytest.skip("promtool not installed; YAML schema test above is the fallback")
    # promtool resolves credentials_file existence — stub it for the check.
    stub = tmp_path / "token"
    stub.write_text("otk_stub\n")
    text = PROMETHEUS_CONFIG.read_text().replace("/etc/prometheus/offtake_scrape_token", str(stub))
    config = tmp_path / "prometheus.yml"
    config.write_text(text)
    result = subprocess.run(["promtool", "check", "config", str(config)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr + result.stdout
