import type { RouteObject } from "react-router-dom";
import LineageScreen from "./LineageScreen";

/**
 * Lineage route (add-lineage-blast-radius, D5): nested under a pathless
 * "Data sources" area so the breadcrumb reads Data sources / Lineage while
 * `/data-sources` stays Freshness's own address.
 */
export const lineageRoutes: RouteObject[] = [
  {
    handle: { crumb: "Data sources" },
    children: [
      {
        path: "/lineage",
        handle: { crumb: "Lineage", to: "/lineage" },
        element: <LineageScreen />,
      },
    ],
  },
];