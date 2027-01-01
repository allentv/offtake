import type { RouteObject } from "react-router-dom";
import type { Crumb } from "../../app/App";
import JobDetail from "./JobDetail";
import NewJob from "./NewJob";

const jobCrumb: Crumb = ({ params }) => params.jobName ?? "";

/**
 * Detail route for /jobs/:jobName. Nest it under the Orchestration →
 * Jobs routes (which carry the "Orchestration"/"Jobs" crumbs) so the
 * area → list → detail breadcrumb resolves; the crumb here adds the name.
 */
export const jobDetailRoutes: RouteObject[] = [
  {
    path: "/jobs/:jobName",
    handle: { crumb: jobCrumb },
    element: <JobDetail />,
  },
];

/**
 * Scaffolding route (add-job-scaffold D5): /jobs/new sits beside the
 * detail route under the /jobs parent. react-router ranks static segments
 * above the :jobName dynamic segment, so the deep link opens the New job
 * screen (crumb completing Orchestration → Jobs → New job) while every
 * existing job name still resolves to its detail screen.
 */
export const jobRoutes: RouteObject[] = [
  {
    path: "/jobs/new",
    handle: { crumb: "New job" },
    element: <NewJob />,
  },
  ...jobDetailRoutes,
];
