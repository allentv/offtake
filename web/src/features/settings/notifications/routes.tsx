import type { RouteObject } from "react-router-dom";
import NotificationsScreen from "./NotificationsScreen";

/**
 * Notification settings route (add-notification-settings, design D5):
 * deep-linkable at /settings/notifications under a pathless "Settings"
 * area crumb — the breadcrumb shape settings-nav D2 describes. The nav
 * entry itself lands separately in add-settings-nav (D3).
 */
export const notificationSettingsRoutes: RouteObject[] = [
  {
    handle: { crumb: "Settings" },
    children: [
      {
        path: "/settings/notifications",
        handle: { crumb: "Notification settings" },
        element: <NotificationsScreen />,
      },
    ],
  },
];