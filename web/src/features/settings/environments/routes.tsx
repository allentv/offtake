import type { RouteObject } from "react-router-dom";
import EnvironmentsScreen from "./EnvironmentsScreen";

/**
 * Environment settings route (add-environment-settings, design D5):
 * deep-linkable at /settings/environments under the same pathless
 * "Settings" area crumb as the notification screen. The nav entry lands
 * separately in add-settings-nav.
 */
export const environmentSettingsRoutes: RouteObject[] = [
  {
    handle: { crumb: "Settings" },
    children: [
      {
        path: "/settings/environments",
        handle: { crumb: "Environment settings" },
        element: <EnvironmentsScreen />,
      },
    ],
  },
];