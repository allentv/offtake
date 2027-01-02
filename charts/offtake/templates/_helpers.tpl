{{/*
Common names, labels, derived values and env fragments for the Offtake chart.
Service names `airflow` and `ui-api` are fixed (see their templates): the
Caddyfile both compose and Dockerfile.proxy consume reverse-proxies those
exact hostnames.
*/}}

{{- define "offtake.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "offtake.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "offtake.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "offtake.labels" -}}
helm.sh/chart: {{ include "offtake.chart" . }}
{{ include "offtake.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "offtake.selectorLabels" -}}
app.kubernetes.io/name: {{ include "offtake.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* Chart-managed credentials Secret (inline values only; existingSecret wins). */}}
{{- define "offtake.credentialsSecretName" -}}
{{- printf "%s-credentials" (include "offtake.fullname" .) -}}
{{- end -}}

{{- define "offtake.imagePullSecrets" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
{{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/*
AIRFLOW__WEBSERVER__BASE_URL (design D8): explicit value wins; otherwise the
Ingress host (https when TLS is configured, http otherwise), else the compose
default for port-forward access.
*/}}
{{- define "offtake.airflowBaseUrl" -}}
{{- if .Values.airflow.baseUrl -}}
{{- .Values.airflow.baseUrl -}}
{{- else if .Values.ingress.enabled -}}
{{- $host := (first .Values.ingress.hosts).host -}}
{{- $scheme := ternary "https" "http" (gt (len .Values.ingress.tls) 0) -}}
{{- printf "%s://%s/airflow" $scheme $host -}}
{{- else -}}
{{- "http://localhost:8080/airflow" -}}
{{- end -}}
{{- end -}}

{{/* Object-store credentials env (AWS keys as Secret references, endpoint/root plain). */}}
{{- define "offtake.env.s3" -}}
- name: OFFTAKE_ARTIFACTS_ROOT
  value: {{ .Values.s3.artifactsRoot | quote }}
- name: AWS_ENDPOINT_URL
  value: {{ .Values.s3.endpoint | quote }}
- name: AWS_ACCESS_KEY_ID
  valueFrom:
    secretKeyRef:
      name: {{ .Values.s3.existingSecret | default (include "offtake.credentialsSecretName" .) }}
      key: {{ .Values.s3.accessKeyKey }}
- name: AWS_SECRET_ACCESS_KEY
  valueFrom:
    secretKeyRef:
      name: {{ .Values.s3.existingSecret | default (include "offtake.credentialsSecretName" .) }}
      key: {{ .Values.s3.secretKeyKey }}
{{- end -}}

{{/*
Warehouse env for dbt-executing workloads (design D1/D4). Emitted only when
set: an OFFTAKE_WAREHOUSE_TYPE present-but-empty is a config error in
profiles.py, so the chart omits the switch rather than shipping "".
*/}}
{{- define "offtake.env.warehouse" -}}
{{- if .Values.warehouse.type }}
- name: OFFTAKE_WAREHOUSE_TYPE
  value: {{ .Values.warehouse.type | quote }}
{{- end }}
{{- with .Values.warehouse.db.host }}
- name: OFFTAKE_DB_HOST
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.port }}
- name: OFFTAKE_DB_PORT
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.name }}
- name: OFFTAKE_DB_NAME
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.user }}
- name: OFFTAKE_DB_USER
  value: {{ . | quote }}
{{- end }}
{{- if or .Values.warehouse.db.password .Values.warehouse.existingSecret }}
- name: OFFTAKE_DB_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.warehouse.existingSecret | default (include "offtake.credentialsSecretName" .) }}
      key: {{ .Values.warehouse.passwordKey }}
{{- end }}
{{- with .Values.warehouse.db.sslmode }}
- name: OFFTAKE_DB_SSLMODE
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.project }}
- name: OFFTAKE_DB_PROJECT
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.dataset }}
- name: OFFTAKE_DB_DATASET
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.account }}
- name: OFFTAKE_DB_ACCOUNT
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.warehouse }}
- name: OFFTAKE_DB_WAREHOUSE
  value: {{ . | quote }}
{{- end }}
{{- with .Values.warehouse.db.role }}
- name: OFFTAKE_DB_ROLE
  value: {{ . | quote }}
{{- end }}
{{- end -}}

{{/* Alert channels shared by airflow and ui-api (compose placement). */}}
{{- define "offtake.env.alerts" -}}
{{- if or .Values.alerts.slackWebhookUrl .Values.alerts.existingSecret }}
- name: OFFTAKE_SLACK_WEBHOOK_URL
  valueFrom:
    secretKeyRef:
      name: {{ .Values.alerts.existingSecret | default (include "offtake.credentialsSecretName" .) }}
      key: {{ .Values.alerts.webhookKey }}
{{- end }}
- name: OFFTAKE_ALERT_EMAIL
  value: {{ .Values.alerts.alertEmail | quote }}
- name: AIRFLOW__SMTP__SMTP_HOST
  value: {{ .Values.smtp.host | quote }}
- name: AIRFLOW__SMTP__SMTP_PORT
  value: {{ .Values.smtp.port | quote }}
- name: AIRFLOW__SMTP__SMTP_USER
  value: {{ .Values.smtp.user | quote }}
{{- if or .Values.smtp.password .Values.smtp.existingSecret }}
- name: AIRFLOW__SMTP__SMTP_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.smtp.existingSecret | default (include "offtake.credentialsSecretName" .) }}
      key: {{ .Values.smtp.passwordKey }}
{{- end }}
- name: AIRFLOW__SMTP__SMTP_MAIL_FROM
  value: {{ .Values.smtp.mailFrom | quote }}
{{- end -}}

{{/*
Full env for the airflow webserver and scheduler (compose `airflow` service,
minus the pieces each template adds itself). The metadata URL is assembled by
the start command from AIRFLOW_DB_* + the secret password — no credential ever
lands in a workload manifest.
*/}}
{{- define "offtake.airflowEnv" -}}
- name: AIRFLOW__CORE__EXECUTOR
  value: {{ .Values.airflow.executor | quote }}
- name: AIRFLOW__CORE__LOAD_EXAMPLES
  value: {{ .Values.airflow.loadExamples | quote }}
- name: AIRFLOW__WEBSERVER__BASE_URL
  value: {{ include "offtake.airflowBaseUrl" . | quote }}
- name: AIRFLOW__API__AUTH_BACKENDS
  value: {{ .Values.airflow.api.authBackends | quote }}
- name: AIRFLOW_BASE_URL
  value: {{ .Values.airflow.internalBaseUrl | quote }}
- name: AIRFLOW_DB_HOST
  value: {{ .Values.airflow.database.host | quote }}
- name: AIRFLOW_DB_PORT
  value: {{ .Values.airflow.database.port | quote }}
- name: AIRFLOW_DB_NAME
  value: {{ .Values.airflow.database.name | quote }}
- name: AIRFLOW_DB_USER
  value: {{ .Values.airflow.database.user | quote }}
- name: AIRFLOW_DB_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.airflow.database.existingSecret | default (include "offtake.credentialsSecretName" .) }}
      key: {{ .Values.airflow.database.passwordKey | default "database-password" }}
{{- if or .Values.airflow.api.password .Values.airflow.api.existingSecret }}
- name: OFFTAKE_AIRFLOW_API_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ .Values.airflow.api.existingSecret | default (include "offtake.credentialsSecretName" .) }}
      key: {{ .Values.airflow.api.passwordKey }}
{{- end }}
- name: OFFTAKE_JOB_RETRIES
  value: {{ .Values.airflow.jobRetries | quote }}
- name: OFFTAKE_APPLY_POOL_SLOTS
  value: {{ .Values.airflow.applyPoolSlots | quote }}
- name: OFFTAKE_DUCKDB_PATH
  value: {{ .Values.warehouse.duckdbPath | quote }}
{{ include "offtake.env.s3" . }}
{{ include "offtake.env.warehouse" . }}
{{ include "offtake.env.alerts" . }}
{{- end -}}
