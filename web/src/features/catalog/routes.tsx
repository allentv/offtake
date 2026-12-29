import type { RouteObject } from "react-router-dom";
import type { Crumb } from "../../app/App";
import { CatalogDetail, CatalogList } from "./CatalogScreen";

const relationCrumb: Crumb = ({ params }) => params.uniqueId ?? "";

/**
 * Catalog routes (add-catalog-support, D5): list at /catalog and relation
 * detail at /catalog/:uniqueId, nested under a pathless "Data sources" area
 * (the lineage pattern) so the breadcrumb reads Data sources → Catalog →
 * relation while /data-sources stays Freshness's own address.
 */
export const catalogRoutes: RouteObject[] = [
  {
    handle: { crumb: "Data sources" },
    children: [
      {
        path: "/catalog",
        handle: { crumb: "Catalog", to: "/catalog" },
        element: <CatalogList />,
      },
      {
        path: "/catalog/:uniqueId",
        handle: { crumb: relationCrumb },
        element: <CatalogDetail />,
      },
    ],
  },
];
