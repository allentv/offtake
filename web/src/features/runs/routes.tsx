import type { RouteObject } from "react-router-dom";
import RunDetail from "./RunDetail";
import { runSlug } from "./format";

/**
 * Run detail routes (routing contract): exported for the integration owner
 * to spread under the Orchestration route. The pathless parent contributes
 * the "Runs" breadcrumb so the detail screen reads Orchestration / Runs /
 * <run id>; the run id comes from the detail route's params crumb.
 */
export const runDetailRoutes: RouteObject[] = [
  {
    // Pathless sibling of /runs, so it needs an explicit link target.
    handle: { crumb: "Runs", to: "/runs" },
    children: [
      {
        path: "/runs/:runId",
        handle: {
          crumb: ({ params }: { params: Record<string, string | undefined> }) =>
            runSlug(params.runId ?? ""),
        },
        element: <RunDetail />,
      },
    ],
  },
];
