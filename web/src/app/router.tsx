import { Navigate, createBrowserRouter, type RouteObject } from "react-router-dom";
import App from "./App";
import { catalogRoutes } from "../features/catalog/routes";
import FreshnessScreen from "../features/freshness/FreshnessScreen";
import JobsList from "../features/jobs/JobsList";
import { jobDetailRoutes } from "../features/jobs/routes";
import { lineageRoutes } from "../features/lineage/routes";
import RunsList from "../features/runs/RunsList";
import { runDetailRoutes } from "../features/runs/routes";
import { environmentSettingsRoutes } from "../features/settings/environments/routes";
import { notificationSettingsRoutes } from "../features/settings/notifications/routes";

/**
 * URL-per-screen routes (app-shell spec): deep links and refresh preserve
 * the screen; route handles feed the area → list → detail breadcrumb.
 * Detail routes join in tasks 4.2 / 5.2 with their screens.
 */
export const routes: RouteObject[] = [
  {
    path: "/",
    element: <App />,
    children: [
      { index: true, element: <Navigate to="/jobs" replace /> },
      {
        id: "orchestration",
        handle: { crumb: "Orchestration" },
        children: [
          {
            path: "/jobs",
            handle: { crumb: "Jobs", to: "/jobs" },
            children: [{ index: true, element: <JobsList /> }, ...jobDetailRoutes],
          },
          { path: "/runs", handle: { crumb: "Runs", to: "/runs" }, element: <RunsList /> },
          ...runDetailRoutes,
        ],
      },
      {
        path: "/data-sources",
        handle: { crumb: "Data sources" },
        element: <FreshnessScreen />,
      },
      ...lineageRoutes,
      ...catalogRoutes,
      ...notificationSettingsRoutes,
      ...environmentSettingsRoutes,
    ],
  },
];

export const router = createBrowserRouter(routes);
