import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { StatusChip, type RunStatus } from "../../app/StatusChip";
import { formatDuration, formatTimestamp } from "./format";

/** One DAG step from the run detail payload (ordered timeline). */
export interface StepRow {
  task: string;
  state: string | null;
  status: RunStatus;
  duration_seconds: number | null;
  start_date: string | null;
}

/** Step column without the task cell — built per render so the task cell
 *  can link its step to the selected log. */
const STEP_COLUMNS: Column<StepRow>[] = [
  { key: "status", header: "State", render: (step) => <StatusChip status={step.status} /> },
  { key: "start", header: "Started", render: (step) => formatTimestamp(step.start_date) },
  { key: "duration", header: "Duration", render: (step) => formatDuration(step.duration_seconds) },
];

export function StepsSection({
  steps,
  logs,
  activeStep,
  onSelect,
}: {
  steps: StepRow[];
  logs: Record<string, string> | null;
  activeStep: string | null;
  onSelect: (step: string) => void;
}) {
  const stepColumns: Column<StepRow>[] = [
    {
      key: "task",
      header: "Step",
      // A step with captured logs is a button that selects its log viewer
      // and sets ?step= (F27); steps without logs stay plain text.
      render: (step) =>
        logs !== null && Object.hasOwn(logs, step.task) ? (
          <button
            type="button"
            onClick={() => onSelect(step.task)}
            aria-current={activeStep === step.task ? "step" : undefined}
            className={`-mx-1 w-full rounded px-1 py-0.5 text-left ${
              activeStep === step.task
                ? "font-medium text-accent"
                : "font-medium hover:text-accent hover:underline"
            }`}
          >
            {step.task}
          </button>
        ) : (
          step.task
        ),
    },
    ...STEP_COLUMNS,
  ];

  return (
    <section className="space-y-3">
      <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">Steps</h2>
      {steps.length === 0 ? (
        <EmptyState
          title="No steps recorded"
          hint="Airflow reported no task instances for this run."
        />
      ) : (
        <DataTable
          caption="Run steps"
          columns={stepColumns}
          rows={steps}
          rowKey={(step) => step.task}
        />
      )}
    </section>
  );
}