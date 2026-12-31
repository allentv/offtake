import type { RouteObject } from "react-router-dom";
import { requireSession } from "../../app/session";
import DeviceApprovalScreen from "./DeviceApprovalScreen";

/**
 * Device-approval route (add-dev-proxy design D1): outside the app shell
 * like login — no nav, no breadcrumb — but with its own session guard so
 * an unauthenticated open goes through /login first and returns here with
 * `next` carrying the request_id.
 */
export const deviceRoutes: RouteObject[] = [
  {
    path: "/devices/approve",
    loader: requireSession,
    element: <DeviceApprovalScreen />,
  },
];
