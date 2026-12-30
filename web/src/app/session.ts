/** Session type and route guard (add-login, design D1/D6/D7). */

import { redirect, type LoaderFunctionArgs } from "react-router-dom";
import { ApiError, apiGet } from "./api";

export interface Session {
  subject: string;
  method: string;
}

/**
 * Loader guard for the protected app tree: a signed-out deep link
 * redirects to /login carrying where it wanted to go; every other failure
 * (API unreachable, 5xx) keeps rendering — the screens already surface
 * their own error notices with retry.
 */
export async function requireSession({ request }: LoaderFunctionArgs): Promise<Session | null> {
  try {
    return await apiGet<Session>("/api/auth/session");
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      const url = new URL(request.url);
      throw redirect(`/login?next=${encodeURIComponent(url.pathname + url.search)}`);
    }
    return null;
  }
}
