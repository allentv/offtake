import type { RouteObject } from "react-router-dom";
import ApprovalsScreen from "./ApprovalsScreen";

/**
 * Approvals route (add-prod-apply-approval design D7): deep-linkable at
 * /approvals under the Orchestration area crumb — nav entry and screen
 * ship together with the route.
 */
export const approvalRoutes: RouteObject[] = [
  {
    path: "/approvals",
    handle: { crumb: "Approvals", to: "/approvals" },
    element: <ApprovalsScreen />,
  },
];
