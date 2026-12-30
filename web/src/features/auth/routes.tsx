import type { RouteObject } from "react-router-dom";
import LoginScreen from "./LoginScreen";

/**
 * Login route (add-login, design D6): lives outside the app shell — its
 * own top-level route, no nav, no breadcrumb; success returns to `next`
 * (or the default landing) via the guard in app/session.ts.
 */
export const loginRoutes: RouteObject[] = [{ path: "/login", element: <LoginScreen /> }];
