/** Job and run payload shapes served by the control-plane API (design D3). */

export interface JobRow {
  name: string;
  schedule: string | null;
  dbt_args: string[];
  freshness: boolean;
  docs_refresh: boolean;
  apply: boolean;
  environment: string;
}

export interface JobsResponse {
  jobs: JobRow[];
}

export interface JobRun {
  run_id: string;
  job: string;
  state: string | null;
  status: string;
  trigger: string | null;
  start_date: string | null;
  end_date: string | null;
  duration_seconds: number | null;
}

export interface RunsResponse {
  runs: JobRun[];
}
