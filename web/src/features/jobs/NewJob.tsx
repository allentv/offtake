import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, apiPost, type Problem } from "../../app/api";
import { useApi } from "../../app/useApi";
import { CopyBlock } from "./CopyBlock";
import {
  BOOLEAN_FIELDS,
  PRESET_FIELDS,
  PRESET_NAMES,
  generateJobSpec,
  inputForField,
  type JobForm,
  type PresetName,
} from "./scaffold";

/** Debounce before POSTing the generated YAML (design D5): one validate
 *  call per settle, never one per keystroke. */
const VALIDATE_DEBOUNCE_MS = 300;

interface TemplatesResponse {
  presets: Record<string, string>;
}

interface ValidateSummary {
  valid: true;
  version: number;
  project: string;
  jobs: { name: string; schedule?: string | null; target?: string | null; apply: boolean }[];
}

interface ValidationResult {
  /** The exact YAML text this result is for — the copy block shows only it. */
  yaml: string;
  ok: boolean;
  error: ApiError | null;
}

/** One inline field-level error: the envelope message plus the offending
 *  field path (e.g. jobs[0].target), shown under its own input. */
function FieldError({ error }: { error: { message: string; field?: string } }) {
  return (
    <p role="alert" className="mt-1 text-sm text-red-700">
      {error.message}
      {error.field ? <code className="ml-1 rounded bg-red-50 px-1 py-0.5">{error.field}</code> : null}
    </p>
  );
}

const textInputClass =
  "w-full rounded border border-border bg-surface px-2.5 py-1 text-sm text-fg placeholder:text-muted";

/**
 * New job screen (add-job-scaffold, spec "The New job screen validates as
 * the user edits"): preset picker + job fields generate YAML client-side,
 * which is validated through POST /api/jobs/validate as the user edits —
 * results render inline, with no navigation. The flow ends at the copy
 * block: no save, edit, delete, or scheduling control exists here.
 */
export default function NewJob() {
  const [preset, setPreset] = useState<PresetName>("nightly");
  const [project, setProject] = useState("");
  const [job, setJob] = useState<JobForm>(PRESET_FIELDS.nightly);
  // Nothing is validated until the user edits: a fresh screen has no errors
  // to report yet, and validation is specified to run "as the user edits".
  const [edited, setEdited] = useState(false);
  const [result, setResult] = useState<ValidationResult | null>(null);
  const [checking, setChecking] = useState(false);
  // Monotonic sequence: a response for an older YAML never lands on top of
  // a newer one.
  const seqRef = useRef(0);

  const templates = useApi<TemplatesResponse>("/api/jobs/templates");
  // Presets are the endpoint's to enumerate (spec fixes nightly/manual/
  // apply); the static names cover loading and error states.
  const presetsFromApi = templates.data?.presets;
  const presetOptions: string[] =
    presetsFromApi && Object.keys(presetsFromApi).length > 0
      ? Object.keys(presetsFromApi)
      : [...PRESET_NAMES];

  const yaml = useMemo(() => generateJobSpec({ project, job }), [project, job]);

  useEffect(() => {
    if (!edited) return undefined;
    const seq = ++seqRef.current;
    const timer = window.setTimeout(() => {
      setChecking(true);
      apiPost<ValidateSummary>("/api/jobs/validate", { yaml })
        .then(() => {
          if (seq === seqRef.current) setResult({ yaml, ok: true, error: null });
        })
        .catch((caught: unknown) => {
          if (seq !== seqRef.current) return;
          const error =
            caught instanceof ApiError ? caught : new ApiError(0, "unknown_error", String(caught));
          setResult({ yaml, ok: false, error });
        })
        .finally(() => {
          if (seq === seqRef.current) setChecking(false);
        });
    }, VALIDATE_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [edited, yaml]);

  const touch = () => {
    if (!edited) setEdited(true);
  };
  const setJobField = <K extends keyof JobForm>(key: K, value: JobForm[K]) => {
    touch();
    setJob((current) => ({ ...current, [key]: value }));
  };
  const changeProject = (value: string) => {
    touch();
    setProject(value);
  };
  const choosePreset = (name: string) => {
    touch();
    setPreset(name as PresetName);
    setJob(PRESET_FIELDS[name as PresetName] ?? PRESET_FIELDS.nightly);
  };

  // Every violation the envelope carried, in document order
  // (reconcile-validation-reporting): a path that names an input renders
  // under it, everything else form-level above the form. YAML and shape
  // failures carry no list and stand alone as a single problem.
  const failure = result && !result.ok ? result.error : null;
  // Copied so the fallback below never mutates the error's own array.
  const problemList: Problem[] = failure ? [...(failure.problems ?? [])] : [];
  if (failure && problemList.length === 0) {
    problemList.push({ message: failure.message, field: failure.field });
  }
  const fieldErrors = new Map<string, Problem>();
  const formProblems: Problem[] = [];
  for (const problem of problemList) {
    const mappedInput = inputForField(problem.field);
    if (mappedInput) fieldErrors.set(mappedInput, problem);
    else formProblems.push(problem);
  }

  return (
    <div className="mx-auto max-w-3xl space-y-5">
      <div className="space-y-1">
        <h1 className="text-xl font-semibold">New job</h1>
        <p className="text-sm text-muted">
          Pick a preset, shape the job fields, and copy the validated YAML into{" "}
          <code>offtake.jobs.yml</code> for a reviewed PR. Nothing is saved to the server.
        </p>
      </div>

      {failure && formProblems.length > 0 ? (
        <div role="alert" className="rounded border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800">
          <ul className="space-y-2">
            {formProblems.map((problem, index) => (
              <li key={`${problem.field ?? failure.code}-${index}`}>
                <p>{problem.message}</p>
                <p className="mt-1 text-xs">
                  {problem.field ? <code>{problem.field}</code> : failure.code}
                  {failure.line !== undefined && failure.column !== undefined
                    ? ` — line ${failure.line}, column ${failure.column}`
                    : ""}
                </p>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <fieldset>
        <legend className="text-sm font-semibold">Preset</legend>
        <div className="mt-2 flex flex-wrap gap-4">
          {presetOptions.map((name) => (
            <label key={name} className="flex items-center gap-1.5 text-sm">
              <input
                type="radio"
                name="preset"
                value={name}
                checked={preset === name}
                onChange={() => choosePreset(name)}
              />
              {name}
            </label>
          ))}
        </div>
      </fieldset>

      <div className="space-y-1">
        <label htmlFor="project" className="block text-sm font-medium">
          Project
        </label>
        <input
          id="project"
          name="project"
          value={project}
          onChange={(event) => changeProject(event.target.value)}
          placeholder="my_dbt_project"
          className={textInputClass}
        />
        {fieldErrors.get("project") ? <FieldError error={fieldErrors.get("project")!} /> : null}
      </div>

      <fieldset className="space-y-3">
        <legend className="text-sm font-semibold">Job</legend>
        <div className="space-y-1">
          <label htmlFor="job-name" className="block text-sm font-medium">
            Name
          </label>
          <input
            id="job-name"
            name="name"
            value={job.name}
            onChange={(event) => setJobField("name", event.target.value)}
            className={textInputClass}
          />
          {fieldErrors.get("name") ? <FieldError error={fieldErrors.get("name")!} /> : null}
        </div>
        <div className="space-y-1">
          <label htmlFor="job-schedule" className="block text-sm font-medium">
            Schedule
          </label>
          <input
            id="job-schedule"
            name="schedule"
            value={job.schedule}
            onChange={(event) => setJobField("schedule", event.target.value)}
            placeholder="0 3 * * * (5-field cron; empty = manual only)"
            className={textInputClass}
          />
          {fieldErrors.get("schedule") ? <FieldError error={fieldErrors.get("schedule")!} /> : null}
        </div>
        <div className="space-y-1">
          <label htmlFor="job-select" className="block text-sm font-medium">
            Select
          </label>
          <input
            id="job-select"
            name="select"
            value={job.select}
            onChange={(event) => setJobField("select", event.target.value)}
            placeholder="tag:daily"
            className={textInputClass}
          />
          {fieldErrors.get("select") ? <FieldError error={fieldErrors.get("select")!} /> : null}
        </div>
        <div className="space-y-1">
          <label htmlFor="job-target" className="block text-sm font-medium">
            Target
          </label>
          <input
            id="job-target"
            name="target"
            value={job.target}
            onChange={(event) => setJobField("target", event.target.value)}
            placeholder="dev"
            className={textInputClass}
          />
          {fieldErrors.get("target") ? <FieldError error={fieldErrors.get("target")!} /> : null}
        </div>
        <div className="grid gap-2 sm:grid-cols-2">
          {BOOLEAN_FIELDS.map(({ key, label }) => (
            <div key={key}>
              <label htmlFor={`job-${key}`} className="flex items-center gap-2 text-sm">
                <input
                  id={`job-${key}`}
                  type="checkbox"
                  checked={job[key]}
                  onChange={(event) => setJobField(key, event.target.checked)}
                />
                {label}
              </label>
              {fieldErrors.get(key) ? <FieldError error={fieldErrors.get(key)!} /> : null}
            </div>
          ))}
        </div>
      </fieldset>

      {!edited ? (
        <p className="text-sm text-muted">Validation runs as you edit.</p>
      ) : null}
      {checking ? (
        <p role="status" className="text-sm text-muted">
          Validating…
        </p>
      ) : null}
      {result?.ok ? (
        <div className="space-y-2">
          <p role="status" className="text-sm font-medium text-green-700">
            YAML is valid
          </p>
          <CopyBlock yaml={result.yaml} />
        </div>
      ) : null}
    </div>
  );
}
