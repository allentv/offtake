# OpenTelemetry trace export

The control plane can export a trace per inbound HTTP request to an
operator's collector over OTLP/HTTP. The feature is **off by default**:
no environment variable set means no provider, no exporter, no thread,
and no dependency on any collector — requests behave exactly as before.

## Enabling

Set one standard variable for the `ui-api` service and restart:

```yaml
  ui-api:
    environment:
      OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318
```

(`docker-compose.yml` passes `OTEL_EXPORTER_OTLP_ENDPOINT` through;
that is the whole switch — enabling or disabling needs no code change.)
Point it at any OTLP/HTTP collector, e.g. the OpenTelemetry Collector's
`otlphttp` receiver or a Grafana Cloud/Tempo endpoint.

What you get per request: **one span**, named after the route template
(`/api/ci/runs/{run_id}`, never a raw path with ids in it), carrying
`http.request.method`, `http.route`, and `http.response.status_code`, all
attributed to the service name `offtake-control-plane`.

## Defaults this repo ships

| Knob | Default | Standard variable(s) |
|---|---|---|
| Sampler | `parentbased_always_on` (sample everything, respect upstream decisions) | `OTEL_TRACES_SAMPLER`, `OTEL_TRACES_SAMPLER_ARG` |
| Export interval | 5000 ms | `OTEL_BSP_SCHEDULE_DELAY` (ms) |
| Queue | 2048 spans, **drop-on-full** | `OTEL_BSP_MAX_QUEUE_SIZE` |
| Batch size | 512 spans | `OTEL_BSP_MAX_EXPORT_BATCH_SIZE` |
| Service name | `offtake-control-plane` (fixed, not env-overridable) | — |

Because the control plane is an admin/CI surface with low request volume,
always-on sampling keeps traces complete without cost concerns; lower it
with `OTEL_TRACES_SAMPLER=traceidratio` and
`OTEL_TRACES_SAMPLER_ARG=0.1` if your collector is quota-limited.

## Collector down = dropped spans, never failed requests

Export runs only on the SDK's background batch thread behind the bounded
queue above. If the collector is unreachable or the queue fills, spans
are dropped and the failure appears in logs — responses, latency, and
readiness are unaffected by telemetry being on or off. Requests never
touch the export path; a `traceparent` header from the collector side
cannot influence handling.

## Trace context flows both ways

- **Inbound**: a valid W3C `traceparent` header is continued — your
  caller's trace id stays one trace across the control plane.
- **Outbound**: calls the control plane makes (e.g. to the Airflow API)
  carry `traceparent` for the active trace, so a job triggered through
  Offtake links back to the request that triggered it.

## Metrics stay on Prometheus; traces go to Tempo

Traces are the only OTLP payload — metrics remain the Prometheus text
endpoint documented in [observability.md](observability.md), scraped per
[grafana.md](grafana.md). The usual Grafana path for these traces:

```text
control plane → OTLP/HTTP → collector → Tempo ← Grafana data source
```

Collector-side (a minimal `otlphttp` receiver, a Tempo data source in
Grafana) is operator tooling and documented as an example only. Then in
Grafana: Explore → Tempo → search by service `offtake-control-plane`.

::: warning One signal, one path
If you route control-plane *alert-worthy* conditions through
Alertmanager/Grafana instead of built-in delivery, disable the built-in
evaluator (`OFFTAKE_ALERTS_ENABLED=false`) — see
[alerting.md](alerting.md#control-plane-alerts) and
[grafana.md](grafana.md#alert-routing-replace-never-complement).
:::
