import { useEffect } from "react";
import { Link, NavLink, Outlet, useLocation, useLoaderData, useMatches, useNavigate } from "react-router-dom";
import { apiPost } from "./api";
import type { Session } from "./session";

type NavItem = { to: string; label: string };

/**
 * Route breadcrumb: a static label, or a function of the matched params
 * for detail screens (area → list → detail). A handle's optional `to` makes
 * that crumb a link back to its section; pathless areas stay plain text.
 */
export type Crumb = string | ((ctx: { params: Record<string, string | undefined> }) => string);

interface CrumbEntry {
  label: string;
  to?: string;
}

const ORCHESTRATION_ITEMS: NavItem[] = [
  { to: "/jobs", label: "Jobs" },
  { to: "/runs", label: "Runs" },
  // add-prod-apply-approval (app-shell delta): pending apply requests.
  { to: "/approvals", label: "Approvals" },
];

const DATA_SOURCES: NavItem = { to: "/data-sources", label: "Data sources" };
const LINEAGE: NavItem = { to: "/lineage", label: "Lineage" };
const CATALOG: NavItem = { to: "/catalog", label: "Catalog" };
// add-develop-screen: the develop loop's UI leg — a single screen, so it
// sits beside the other standalone entries rather than in an area group.
const DEVELOP: NavItem = { to: "/develop", label: "Develop" };

// Settings is its own top-level area, last in the nav (settings-nav D1):
// it describes the deployment, not data assets.
const SETTINGS_ITEMS: NavItem[] = [
  { to: "/settings/notifications", label: "Notification settings" },
  { to: "/settings/environments", label: "Environment settings" },
];

function navLinkClass({ isActive }: { isActive: boolean }): string {
  // The active tint is accent/10 over white (#e7f0f2); accent-strong on it
  // measures 7.98:1 (the plain accent would still pass at 5.42:1).
  return isActive
    ? "block rounded px-2 py-1.5 text-sm font-medium bg-accent/10 text-accent-strong"
    : "block rounded px-2 py-1.5 text-sm hover:bg-surface-alt";
}

export default function App() {
  const { pathname } = useLocation();
  const matches = useMatches();
  // Loader data when guarded (production router); tests that render the
  // shell without the guard see undefined and simply show no identity.
  const session = useLoaderData() as Session | null | undefined;
  const navigate = useNavigate();
  const handleLogout = async () => {
    try {
      await apiPost("/api/auth/logout");
    } catch {
      // Revocation unreachable: the local redirect still applies; the
      // server drops the session at its TTL.
    }
    navigate("/login", { replace: true });
  };
  const crumbs = matches.flatMap<CrumbEntry>((match) => {
    const handle = match.handle as { crumb?: Crumb; to?: string } | undefined;
    if (!handle?.crumb) return [];
    const label =
      typeof handle.crumb === "function" ? handle.crumb({ params: match.params }) : handle.crumb;
    return [{ label, to: handle.to }];
  });
  const orchestrationActive = ORCHESTRATION_ITEMS.some(
    (item) => pathname === item.to || pathname.startsWith(`${item.to}/`),
  );
  // One area (Data sources → Freshness / Lineage / Catalog): the area link
  // reads active on any of those screens while the NavLink match keeps
  // aria-current on the exact screen (app-shell spec: nav marks the current
  // area); the catalog's detail path stays within the area too.
  const dataSourcesActive =
    pathname === DATA_SOURCES.to ||
    pathname === LINEAGE.to ||
    pathname === CATALOG.to ||
    pathname.startsWith(`${CATALOG.to}/`);
  // Both settings screens keep the Settings area lit (app-shell spec:
  // nav marks the current area).
  const settingsActive = SETTINGS_ITEMS.some(
    (item) => pathname === item.to || pathname.startsWith(`${item.to}/`),
  );
  // The deepest matched crumb names the page: the area for lists, the record
  // for detail screens; an unmatched path falls back to the brand alone.
  const pageTitle = crumbs[crumbs.length - 1]?.label;
  useEffect(() => {
    document.title = pageTitle ? `${pageTitle} · Offtake` : "Offtake";
  }, [pageTitle]);

  return (
    <div className="flex min-h-screen">
      <a
        href="#main"
        className="fixed left-4 top-3 z-50 -translate-y-20 rounded bg-fg px-3 py-2 text-sm font-medium text-surface focus:translate-y-0 focus:outline-none focus:ring-2 focus:ring-accent focus:ring-offset-2"
      >
        Skip to content
      </a>
      <aside className="hidden w-56 shrink-0 border-r border-border md:block">
        <div className="flex items-center gap-2 px-4 py-4 text-base font-semibold tracking-tight">
          <img src="/logo.svg" alt="" className="h-5 w-5" />
          Offtake
        </div>
        <nav aria-label="Primary" className="flex flex-col gap-3 px-2 pb-4">
          <div>
            <div
              className={`px-2 pb-1 text-xs font-semibold uppercase tracking-wide ${
                orchestrationActive ? "text-accent" : "text-muted"
              }`}
              data-current-area={orchestrationActive ? "true" : "false"}
            >
              Orchestration
            </div>
            {ORCHESTRATION_ITEMS.map((item) => (
              <NavLink key={item.to} to={item.to} className={navLinkClass}>
                {item.label}
              </NavLink>
            ))}
          </div>
          <div>
            <NavLink
              to={DATA_SOURCES.to}
              className={navLinkClass({ isActive: dataSourcesActive })}
              data-current-area={dataSourcesActive ? "true" : "false"}
            >
              {DATA_SOURCES.label}
            </NavLink>
            <NavLink to={DEVELOP.to} className={navLinkClass}>
              {DEVELOP.label}
            </NavLink>
            <NavLink to={LINEAGE.to} className={navLinkClass}>
              {LINEAGE.label}
            </NavLink>
            <NavLink to={CATALOG.to} className={navLinkClass}>
              {CATALOG.label}
            </NavLink>
          </div>
          <div>
            <div
              className={`px-2 pb-1 text-xs font-semibold uppercase tracking-wide ${
                settingsActive ? "text-accent" : "text-muted"
              }`}
              data-current-area={settingsActive ? "true" : "false"}
            >
              Settings
            </div>
            {SETTINGS_ITEMS.map((item) => (
              <NavLink key={item.to} to={item.to} className={navLinkClass}>
                {item.label}
              </NavLink>
            ))}
          </div>
          <div className="border-t border-border pt-3">
            {/* Docs are served by the proxy, not a route: a plain anchor
                keeps the full page load. */}
            <a
              href="/docs/"
              className="block rounded px-2 py-1.5 text-sm text-muted hover:bg-surface-alt"
            >
              Docs
            </a>
          </div>
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Below md the fixed sidebar collapses into this compact bar so
            <main> keeps the full width: the same links in one wrapping row —
            no drawer, nothing hidden behind a toggle. */}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-border px-4 py-2 md:hidden">
          <div className="flex items-center gap-2 text-base font-semibold tracking-tight">
            <img src="/logo.svg" alt="" className="h-5 w-5" />
            Offtake
          </div>
          <nav aria-label="Primary" className="flex flex-wrap items-center gap-x-1">
            {ORCHESTRATION_ITEMS.map((item) => (
              <NavLink key={item.to} to={item.to} className={navLinkClass}>
                {item.label}
              </NavLink>
            ))}
            <NavLink
              to={DATA_SOURCES.to}
              className={navLinkClass({ isActive: dataSourcesActive })}
              data-current-area={dataSourcesActive ? "true" : "false"}
            >
              {DATA_SOURCES.label}
            </NavLink>
            <NavLink to={DEVELOP.to} className={navLinkClass}>
              {DEVELOP.label}
            </NavLink>
            <NavLink to={LINEAGE.to} className={navLinkClass}>
              {LINEAGE.label}
            </NavLink>
            <NavLink to={CATALOG.to} className={navLinkClass}>
              {CATALOG.label}
            </NavLink>
            {SETTINGS_ITEMS.map((item) => (
              <NavLink key={item.to} to={item.to} className={navLinkClass}>
                {item.label}
              </NavLink>
            ))}
            {/* Docs are served by the proxy, not a route: a plain anchor
                keeps the full page load. */}
            <a
              href="/docs/"
              className="block rounded px-2 py-1.5 text-sm text-muted hover:bg-surface-alt"
            >
              Docs
            </a>
          </nav>
        </div>
        <header className="flex items-center gap-4 border-b border-border px-6 py-3">
          <nav aria-label="Breadcrumb" className="min-w-0 flex-1">
            <ol className="flex flex-wrap items-center gap-1 text-sm text-muted">
              {crumbs.map((crumb, index) => {
                const isCurrent = index === crumbs.length - 1;
                return (
                  <li key={`${crumb.label}-${index}`} className="flex items-center gap-1">
                    {index > 0 ? <span aria-hidden="true">/</span> : null}
                    {isCurrent ? (
                      <span className="font-medium text-fg" aria-current="page">
                        {crumb.label}
                      </span>
                    ) : crumb.to ? (
                      <Link to={crumb.to} className="hover:text-fg hover:underline">
                        {crumb.label}
                      </Link>
                    ) : (
                      <span>{crumb.label}</span>
                    )}
                  </li>
                );
              })}
            </ol>
          </nav>
          {session?.subject ? (
            <div className="flex shrink-0 items-center gap-3">
              <span className="text-sm text-muted">{session.subject}</span>
              <button
                type="button"
                onClick={handleLogout}
                className="rounded border border-border px-3 py-1 text-sm font-medium hover:bg-surface-alt"
              >
                Log out
              </button>
            </div>
          ) : null}
        </header>
        <main id="main" tabIndex={-1} className="min-w-0 flex-1 px-6 py-5">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
