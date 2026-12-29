import type { RouteObject } from "react-router-dom";
import RunDetail from "./RunDetail";

/**
 * Run detail routes (routing contract): exported for the integration owner
 * to spread under the Orchestration route. The pathless parent contributes
 * the "Runs" breadcrumb so the detail screen reads Orchestration / Runs /
 * <run id>; the run id comes from the detail route's params crumb.
 */
export const runDetailRoutes: RouteObject[] = [
  {
    handle: { crumb: "Runs" },
    children: [
      {
        path: "/runs/:runId",
        handle: {
          crumb: ({ params }: { params: Record<string, string | undefined> }) => params.runId ?? "",
        },
        element: <RunDetail />,
      },
    ],
  },
];
