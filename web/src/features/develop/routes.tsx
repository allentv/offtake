import type { RouteObject } from "react-router-dom";
import DevelopScreen from "./DevelopScreen";

/**
 * Develop route (add-develop-screen): a static top-level screen beside
 * /data-sources; its route handle feeds the breadcrumb ("Develop").
 */
export const developRoutes: RouteObject[] = [
  {
    path: "/develop",
    handle: { crumb: "Develop" },
    element: <DevelopScreen />,
  },
];
