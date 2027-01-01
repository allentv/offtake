import { Navigate, createBrowserRouter, type RouteObject } from "react-router-dom";
import App from "./App";
import { requireSession } from "./session";
import { approvalRoutes } from "../features/approvals/routes";
import { catalogRoutes } from "../features/catalog/routes";
import { developRoutes } from "../features/develop/routes";
import FreshnessScreen from "../features/freshness/FreshnessScreen";
import JobsList from "../features/jobs/JobsList";
import { jobRoutes } from "../features/jobs/routes";
import { lineageRoutes } from "../features/lineage/routes";
import RunsList from "../features/runs/RunsList";
import { runDetailRoutes } from "../features/runs/routes";
import { environmentSettingsRoutes } from "../features/settings/environments/routes";
import { notificationSettingsRoutes } from "../features/settings/notifications/routes";
import { loginRoutes } from "../features/auth/routes";
import { deviceRoutes } from "../features/devices/routes";

/**
 * URL-per-screen routes (app-shell spec): deep links and refresh preserve
 * the screen; route handles feed the area → list → detail breadcrumb.
 * Detail routes join in tasks 4.2 / 5.2 with their screens.
 */
export const routes: RouteObject[] = [
  // Outside the app shell (add-login D6): no guard, no nav, no crumb.
  ...loginRoutes,
  // add-dev-proxy D1: guarded by its own loader — the approval page needs
  // a session but never the nav.
  ...deviceRoutes,
  {
    path: "/",
    element: <App />,
    // add-login D1: signed-out deep links land on /login with `next`
    // preserved; non-401 failures keep rendering (screens own their errors).
    loader: requireSession,
    // Re-run the session check when the screen changes — but never on a
    // query-string-only navigation: filters mirror keystrokes into the
    // URL, and revalidating there would delay every character behind a
    // round-trip (controlled inputs would lose races and drop characters).
    shouldRevalidate: ({ currentUrl, nextUrl }) => currentUrl.pathname !== nextUrl.pathname,
    // Initial paint while the session check runs — the guard's loader is
    // the first thing every protected load waits on.
    hydrateFallbackElement: (
      <div className="flex min-h-screen items-center justify-center bg-surface text-sm text-muted">
        Loading…
      </div>
    ),
    children: [
      { index: true, element: <Navigate to="/jobs" replace /> },
      {
        id: "orchestration",
        handle: { crumb: "Orchestration" },
        children: [
          {
            path: "/jobs",
            handle: { crumb: "Jobs", to: "/jobs" },
            children: [{ index: true, element: <JobsList /> }, ...jobRoutes],
          },
          { path: "/runs", handle: { crumb: "Runs", to: "/runs" }, element: <RunsList /> },
          ...runDetailRoutes,
          ...approvalRoutes,
        ],
      },
      {
        path: "/data-sources",
        handle: { crumb: "Data sources" },
        element: <FreshnessScreen />,
      },
      ...developRoutes,
      ...lineageRoutes,
      ...catalogRoutes,
      ...notificationSettingsRoutes,
      ...environmentSettingsRoutes,
    ],
  },
];

export const router = createBrowserRouter(routes);
