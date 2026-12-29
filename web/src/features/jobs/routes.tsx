import type { RouteObject } from "react-router-dom";
import type { Crumb } from "../../app/App";
import JobDetail from "./JobDetail";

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
