# opentelemetry-export Specification

## Purpose

Export traces from the control-plane HTTP service via OTLP to an operator's
collector so control-plane requests are visible in the operator's tracing
backend (e.g. Grafana Tempo), with the telemetry path opt-in and unable to
affect request handling.

## Requirements

### Requirement: Requests produce spans when export is enabled

When trace export is enabled, the control plane SHALL create a trace span
for each inbound HTTP request it serves, carrying the request's route,
method, and outcome status.

#### Scenario: Request span created

- **WHEN** trace export is enabled and a client request completes
- **THEN** a span for that request, tagged with route, method, and response
  status, is handed to the exporter

### Requirement: Trace export is opt-in via standard configuration

Trace export SHALL be enabled only by configuration: with
`OTEL_EXPORTER_OTLP_ENDPOINT` unset the control plane SHALL run with no
export path and no dependency on any collector; when it is set, spans SHALL
be exported to that endpoint via OTLP over HTTP with the service name
identifying the control plane. Enabling or disabling SHALL require no code
change.

#### Scenario: Endpoint unset — no export path

- **WHEN** the control plane runs with `OTEL_EXPORTER_OTLP_ENDPOINT`
  unset and serves requests
- **THEN** no spans are exported, no connection to any collector is
  attempted, and requests behave exactly as without the feature

#### Scenario: Endpoint set — spans exported

- **WHEN** `OTEL_EXPORTER_OTLP_ENDPOINT` is set to a reachable collector
  and a client request completes
- **THEN** the collector receives an OTLP span for the request attributed
  to the control-plane service name

### Requirement: Telemetry failure never affects request handling

Export failures SHALL be contained: if the collector is unreachable or the
span queue is full, spans MAY be dropped, but requests SHALL still complete
with their normal responses, SHALL NOT block on the export path beyond the
bounded queue, and export errors SHALL be logged rather than raised.

#### Scenario: Collector down

- **WHEN** the configured collector is unreachable while clients send
  requests
- **THEN** every request completes with its normal response and latency,
  and export errors appear only in logs

#### Scenario: Queue full

- **WHEN** the bounded span queue fills because exports cannot keep up
- **THEN** additional spans are dropped without delaying or failing any
  request

### Requirement: W3C trace context propagates across service boundaries

While trace export is enabled, the control plane SHALL honor an incoming
W3C `traceparent` header, continuing the caller's trace, and SHALL attach
`traceparent` to its outbound HTTP calls, so one logical operation stays
one trace across the caller, the control plane, and its downstream
services.

#### Scenario: Inbound trace continued

- **WHEN** a request arrives carrying a valid `traceparent` header
- **THEN** the request's span belongs to the trace identified by that
  header

#### Scenario: Outbound calls carry context

- **WHEN** the control plane makes an outbound HTTP call while serving a
  traced request
- **THEN** the outgoing request carries a `traceparent` header for the
  same trace

### Requirement: Sampling and export tuning use standard OTEL variables

Sampler selection, sampling ratio, and export batching SHALL be
configurable through the standard OpenTelemetry environment variables, and
the defaults chosen by this repo SHALL be documented alongside the
endpoint configuration.

#### Scenario: Sampler reconfigured without code change

- **WHEN** an operator sets the standard sampler environment variables and
  restarts the control plane
- **THEN** the configured sampling policy takes effect with no code change

#### Scenario: Defaults documented

- **WHEN** an operator reads the OpenTelemetry documentation page
- **THEN** it states the default sampler, ratio, and batching behavior this
  repo ships
