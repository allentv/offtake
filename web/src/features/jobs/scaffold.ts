/**
 * Client-side job-spec scaffolding (add-job-scaffold, design D5): form
 * state, the preset seeds, and ONE YAML generator whose field order matches
 * docs/job-spec.md (version → project → jobs[] → name, schedule, select,
 * target, full_refresh, defer, freshness, docs_refresh, apply,
 * approval_exempt). The generated text is what gets validated server-side
 * and copied into offtake.jobs.yml — the screen never writes it anywhere.
 */

export type PresetName = "nightly" | "manual" | "apply";

/** Spec-fixed preset set (the templates endpoint serves exactly these);
 *  used as the picker's fallback while the templates GET is in flight. */
export const PRESET_NAMES: readonly PresetName[] = ["nightly", "manual", "apply"];

export interface JobForm {
  name: string;
  schedule: string;
  select: string;
  target: string;
  fullRefresh: boolean;
  defer: boolean;
  freshness: boolean;
  docsRefresh: boolean;
  apply: boolean;
  approvalExempt: boolean;
}

export interface ScaffoldForm {
  project: string;
  job: JobForm;
}

/** Seed fields per preset — the picker rewrites the job fields to these. */
export const PRESET_FIELDS: Record<PresetName, JobForm> = {
  nightly: {
    name: "nightly",
    schedule: "0 3 * * *",
    select: "",
    target: "dev",
    fullRefresh: false,
    defer: false,
    freshness: false,
    docsRefresh: false,
    apply: false,
    approvalExempt: false,
  },
  manual: {
    name: "manual",
    schedule: "",
    select: "",
    target: "dev",
    fullRefresh: false,
    defer: false,
    freshness: false,
    docsRefresh: false,
    apply: false,
    approvalExempt: false,
  },
  apply: {
    name: "apply",
    schedule: "",
    select: "",
    target: "prod",
    fullRefresh: false,
    defer: false,
    freshness: false,
    docsRefresh: false,
    apply: true,
    approvalExempt: false,
  },
};

/** The boolean subset of JobForm — checkbox toggles only touch these. */
export type BooleanFieldKey =
  | "fullRefresh"
  | "defer"
  | "freshness"
  | "docsRefresh"
  | "apply"
  | "approvalExempt";

/** Boolean toggles in docs/job-spec.md order, as (form key → YAML key). */
export const BOOLEAN_FIELDS: readonly { key: BooleanFieldKey; yamlKey: string; label: string }[] = [
  { key: "fullRefresh", yamlKey: "full_refresh", label: "Full refresh" },
  { key: "defer", yamlKey: "defer", label: "Defer" },
  { key: "freshness", yamlKey: "freshness", label: "Freshness" },
  { key: "docsRefresh", yamlKey: "docs_refresh", label: "Docs refresh" },
  { key: "apply", yamlKey: "apply", label: "Apply (prod)" },
  { key: "approvalExempt", yamlKey: "approval_exempt", label: "Approval exempt" },
];

/** YAML keys → form keys, for mapping server field paths back to inputs. */
const JOB_INPUT_BY_YAML_KEY: Record<string, keyof JobForm> = {
  name: "name",
  schedule: "schedule",
  select: "select",
  target: "target",
  full_refresh: "fullRefresh",
  defer: "defer",
  freshness: "freshness",
  docs_refresh: "docsRefresh",
  apply: "apply",
  approval_exempt: "approvalExempt",
};

/** Quote a string as a double-quoted YAML scalar — cron expressions,
 *  selectors and names may hold YAML-significant characters. */
function yamlScalar(value: string): string {
  return `"${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`;
}

/**
 * Generate the complete job-spec YAML for the current form state — the one
 * generator (D5). Optional keys are emitted only when set, so the output
 * reads like docs/job-spec.md's examples; always-present keys (version,
 * project, name) keep the spec valid by construction.
 */
export function generateJobSpec(form: ScaffoldForm): string {
  const { job } = form;
  const lines = [
    "version: 1",
    `project: ${yamlScalar(form.project)}`,
    "jobs:",
    `  - name: ${yamlScalar(job.name)}`,
  ];
  if (job.schedule) lines.push(`    schedule: ${yamlScalar(job.schedule)}`);
  if (job.select) lines.push(`    select: ${yamlScalar(job.select)}`);
  if (job.target) lines.push(`    target: ${yamlScalar(job.target)}`);
  for (const field of BOOLEAN_FIELDS) {
    if (job[field.key]) lines.push(`    ${field.yamlKey}: true`);
  }
  return `${lines.join("\n")}\n`;
}

/**
 * Map a validate endpoint field path (e.g. `jobs[0].target`) to the form
 * input that owns it; paths that name no single input (version, jobs, …)
 * come back null so the screen shows them form-level instead.
 */
export function inputForField(field: string | undefined): string | null {
  if (!field) return null;
  const jobField = /^jobs\[\d+\]\.(.+)$/.exec(field);
  if (jobField) return JOB_INPUT_BY_YAML_KEY[jobField[1]] ?? null;
  if (field === "project") return "project";
  return null;
}
