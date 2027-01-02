import { fileURLToPath, URL } from "node:url";
import { withMermaid } from "vitepress-plugin-mermaid";

// Docs site for Offtake — VitePress project lives in docs/www/ while the
// markdown sources stay at docs/*.md (srcDir: ".."), so GitHub links like
// docs/ci.md keep working unchanged. Gate: `pnpm build` locally and in
// .github/workflows/docs.yml on every PR; pushes to main publish to
// GitHub Pages (base "/offtake/").
export default withMermaid({
  title: "Offtake",
  description: "Self-hosted, open-source alternative to dbt Cloud",
  base: "/offtake/",
  srcDir: "..",
  // Raw head links don't run through withBase() — the base prefix is
  // written out explicitly for public assets (docs/www/public → dist root).
  head: [
    [
      "link",
      { rel: "icon", type: "image/svg+xml", href: "/offtake/favicon.svg" },
    ],
    [
      "meta",
      {
        name: "theme-color",
        content: "#ffffff",
        media: "(prefers-color-scheme: light)",
      },
    ],
    [
      "meta",
      {
        name: "theme-color",
        content: "#10191b",
        media: "(prefers-color-scheme: dark)",
      },
    ],
  ],
  // Bare localhost URLs in docs/install.md name runtime endpoints of the
  // compose stack, not pages of this site — nothing at build time can
  // resolve them. Everything else stays dead-link-checked.
  ignoreDeadLinks: [/^https?:\/\/(localhost|127\.0\.0\.1)/],
  vite: {
    // VitePress derives its vite root from srcDir ("..") — moving it would
    // unhook .md page-module resolution — so the dep optimizer's include
    // entries also resolve from docs/, where no node_modules exists.
    // Pre-bundle mermaid's whole import graph (fastdom, dagre, d3, …:
    // CJS/UMD transitive deps that crash the client when served raw) by
    // aliasing its bare name to this project's copy below. withMermaid
    // appends its own include entries to this array.
    optimizeDeps: { include: ["mermaid"] },
    publicDir: "www/public",
    resolve: {
      // docs/*.md live outside the project root (srcDir: ".."), so Vite's
      // node_modules walk-up starting at a page never reaches
      // docs/www/node_modules — alias Vue (client + vue/server-renderer in
      // the SSR build) to the copy installed here. All other page imports
      // are vitepress virtual modules or absolute paths.
      alias: [
        { find: "vue", replacement: fileURLToPath(new URL("../node_modules/vue", import.meta.url)) },
        // dayjs "main" is a UMD bundle with no ESM entry, and the dep
        // optimizer's include entries resolve from the vite root (srcDir
        // ".."), where dayjs is not installed — dev serves dayjs.min.js
        // raw and the client dies on the default import. Exact-match bare
        // `dayjs` (regex, so the plugin's dayjs/plugin/* aliases still
        // apply) to the real ESM build, which resolves against the copy
        // in docs/www/node_modules.
        { find: /^dayjs$/, replacement: fileURLToPath(new URL("../node_modules/dayjs/esm/index.js", import.meta.url)) },
        // sanitize-url ships CJS only and hits the same include-resolution
        // gap; alias it so the optimizer pre-bundles (CJS → ESM) instead
        // of serving dist/index.js raw. Exact-match to avoid pinching the
        // mindmap plugin's own instance.
        {
          find: /^@braintree\/sanitize-url$/,
          replacement: fileURLToPath(new URL("../node_modules/@braintree/sanitize-url/dist/index.js", import.meta.url)),
        },
        // withMermaid also pre-bundles cytoscape layouts for mermaid's
        // diagram types; resolve those includes from this project too.
        { find: /^mermaid$/, replacement: fileURLToPath(new URL("../node_modules/mermaid", import.meta.url)) },
        { find: /^cytoscape$/, replacement: fileURLToPath(new URL("../node_modules/cytoscape", import.meta.url)) },
        {
          find: /^cytoscape-cose-bilkent$/,
          replacement: fileURLToPath(new URL("../node_modules/cytoscape-cose-bilkent", import.meta.url)),
        },
      ],
    },
  },
  themeConfig: {
    logo: {
      light: "/logo-light.svg",
      dark: "/logo-dark.svg",
      alt: "Offtake",
    },
    nav: [
      { text: "Home", link: "/" },
      {
        text: "Getting started",
        items: [
          { text: "Installation", link: "/install" },
          { text: "Architecture", link: "/architecture" },
        ],
      },
      {
        text: "How-to guides",
        items: [
          { text: "CI contract", link: "/ci" },
          { text: "Job spec", link: "/job-spec" },
          { text: "Control-plane UI", link: "/ui" },
          { text: "Dev proxy", link: "/dev-proxy" },
          { text: "Develop loop", link: "/develop" },
          { text: "Migrate from dbt Cloud", link: "/migrate-from-dbcloud" },
          { text: "MCP server", link: "/mcp" },
        ],
      },
      {
        text: "Operations",
        items: [
          { text: "Authentication", link: "/authentication" },
          { text: "Authorization", link: "/authorization" },
          { text: "Observability", link: "/observability" },
          { text: "Grafana", link: "/grafana" },
          { text: "OpenTelemetry", link: "/opentelemetry" },
          { text: "Alerting", link: "/alerting" },
          { text: "Kubernetes", link: "/kubernetes" },
          { text: "Verification", link: "/verification" },
        ],
      },
    ],
    sidebar: [
      {
        text: "Getting started",
        items: [
          { text: "Installation", link: "/install" },
          { text: "Architecture", link: "/architecture" },
        ],
      },
      {
        text: "How-to guides",
        items: [
          { text: "CI contract", link: "/ci" },
          { text: "Job spec", link: "/job-spec" },
          { text: "Control-plane UI", link: "/ui" },
          { text: "Dev proxy", link: "/dev-proxy" },
          { text: "Develop loop", link: "/develop" },
          { text: "Migrate from dbt Cloud", link: "/migrate-from-dbcloud" },
          { text: "MCP server", link: "/mcp" },
        ],
      },
      {
        text: "Operations",
        items: [
          { text: "Authentication", link: "/authentication" },
          { text: "Authorization", link: "/authorization" },
          { text: "Observability", link: "/observability" },
          { text: "Grafana", link: "/grafana" },
          { text: "OpenTelemetry", link: "/opentelemetry" },
          { text: "Alerting", link: "/alerting" },
          { text: "Kubernetes", link: "/kubernetes" },
          { text: "Verification", link: "/verification" },
        ],
      },
    ],
    search: { provider: "local" },
    editLink: {
      pattern: "https://github.com/allentv/offtake/edit/main/docs/:path",
      text: "Edit this page on GitHub",
    },
    socialLinks: [{ icon: "github", link: "https://github.com/allentv/offtake" }],
    outline: { level: [2, 3] },
    // Voice: the 404 reads like a dry irrigation channel, not a shrug.
    notFound: {
      code: "404",
      title: "DRY CHANNEL",
      quote: "Nothing flows here. This path leads to a page that does not exist.",
      linkText: "Back to the offtake",
      linkLabel: "go to the homepage",
    },
    footer: {
      message: "Your dbt platform, on your own infrastructure.",
      copyright: "Apache 2.0 license",
    },
  },
  mermaid: {},
});
