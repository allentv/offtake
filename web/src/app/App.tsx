import { Link, NavLink, Outlet, useLocation, useMatches } from "react-router-dom";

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
];

const DATA_SOURCES: NavItem = { to: "/data-sources", label: "Data sources" };

function navLinkClass({ isActive }: { isActive: boolean }): string {
  return isActive
    ? "block rounded px-2 py-1.5 text-sm font-medium bg-accent/10 text-accent"
    : "block rounded px-2 py-1.5 text-sm hover:bg-surface-alt";
}

export default function App() {
  const { pathname } = useLocation();
  const matches = useMatches();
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

  return (
    <div className="flex min-h-screen">
      <aside className="w-56 shrink-0 border-r border-border">
        <div className="px-4 py-4 text-base font-semibold tracking-tight">Offtake</div>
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
            <NavLink to={DATA_SOURCES.to} className={navLinkClass}>
              {DATA_SOURCES.label}
            </NavLink>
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
        <header className="border-b border-border px-6 py-3">
          <nav aria-label="Breadcrumb">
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
        </header>
        <main className="min-w-0 flex-1 px-6 py-5">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
