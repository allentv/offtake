# Tasks

## 1. Generic control-plane send path (design D2, D5; spec "Delivery reuses the run-alerting channels")

- [x] 1.1 Add `notify_signal(level, signal, text, detail)` to
      `src/offtake/alerts.py`: Slack via the existing `_post_json`
      (`alerts.py:196-204`), payload mirroring `_notify`'s shape
      (`alerts.py:179-189`) with `level`/`signal`/`observed`/`threshold`/
      `since`/endpoint pointer — verify with a test asserting the exact
      payload keys and that no env secret value can appear in it.
- [x] 1.2 Route the email side of `notify_signal` through the direct-SMTP
      mechanism of `_send_test_email` (`alerts.py:129-161`) so delivery
      works with no DAG — verify with a test where only SMTP is configured
      and the mail is composed/sent via the smtplib seam without Airflow.
- [x] 1.3 Keep the never-raise contract: every send wrapped so failures
      become `_LOG.warning` (`alerts.py:9-11`) — verify with a test that a
      raising webhook leaves `notify_signal` without raising.

## 2. Evaluator state machine (design D3, D4; spec "Delivery triggers are sustained, deduplicated, and reversible")

- [x] 2.1 Create `src/offtake/control_plane_alerts.py`: per-signal
      `OK → PENDING → FIRED → OK` states, consecutive-eval window
      (default 3), burst threshold (default 5), evaluation interval
      (default 60 s), all env-tunable
      (`OFFTAKE_ALERT_INTERVAL_SECONDS`, `OFFTAKE_ALERT_SUSTAINED_EVALS`,
      `OFFTAKE_ALERT_BURST_COUNT`, `OFFTAKE_ALERT_APPROVAL_AGE_SECONDS`)
      — verify with unit tests driving fake evaluations: flapping recovers
      silently, sustained fires exactly once, burst fires inside one
      interval.
- [x] 2.2 Wire the five signals from the sibling's classification to their
      sources in the `control-plane-observability` metrics module
      (readiness cache, store/audit/timeout counter deltas, approval-age
      gauge) and assert informational metrics (request counts, throttle
      trips, in-flight) never transition a state — verify with tests per
      spec scenario "Informational signals never notify".
- [x] 2.3 Assign levels per D4 (failure: readiness/store/audit; warning:
      approval age, develop timeouts) and add the resolution transition
      (recovery → one message → re-arm) — verify a fired signal sends one
      resolution on recovery and can fire again afterwards.
- [x] 2.4 Retry semantics: `FIRED` is entered only after a successful
      send; a failed send stays pending and retries next evaluation —
      verify a failing-then-recovering channel yields exactly one
      delivered message and no duplicates.

## 3. Lifecycle and configuration (design D6)

- [x] 3.1 Start the evaluator as an idempotent daemon thread in
      `src/offtake/webapi/server.py` `main()` beside
      `audit.start_retention_sweep()` (`server.py:37-44`), following the
      audit sweep pattern (`audit.py:337-351`) — verify starting twice
      creates one thread and shutdown never blocks.
- [x] 3.2 Unconfigured behavior: evaluate but do not send; log the
      "alerting is unconfigured" warning once per firing transition, not
      per interval — verify with a counting log handler across several
      failing evaluations.
- [x] 3.3 `OFFTAKE_ALERTS_ENABLED` kill-switch (default on) — verify
      disabled means zero sends and zero per-interval logging.

## 4. Screen copy and run-alerting delta (design D7; spec MODIFIED "Notification configuration is visible in the UI")

- [x] 4.1 Add the control-plane line to `WHAT_FIRES`
      (`web/src/features/settings/notifications/NotificationsScreen.tsx:28-31`)
      and extend the unconfigured banner (`:88-89`) with control-plane
      silence — verify with the existing screen tests extended for both
      new strings and no secrets rendered.
- [x] 4.2 Confirm the run-alerting delta scenarios match the shipped copy
      (spec scenarios "Control-plane alerts stated" and "Unconfigured
      setup flags control-plane silence").

## 5. Docs (user-visible behavior)

- [x] 5.1 `docs/alerting.md`: add a "Control-plane alerts" section —
      which signals fire at which level, the trigger window/burst/interval
      env vars, resolution messages, and the best-effort/failure contract
      (`docs/alerting.md:14-15`); add the new env vars to
      `docs/install.md`'s environment-variables table — verify links and
      table render.
- [x] 5.2 Cross-check no doc claim contradicts
      `add-control-plane-observability` or
      `add-grafana-opentelemetry-integration` (Alertmanager routing
      replaces, not complements, built-in delivery — design Risks).
