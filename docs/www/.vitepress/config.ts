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
    publicDir: "www/public",
    resolve: {
      // docs/*.md live outside the project root (srcDir: ".."), so Vite's
      // node_modules walk-up starting at a page never reaches
      // docs/www/node_modules — alias Vue (client + vue/server-renderer in
      // the SSR build) to the copy installed here. All other page imports
      // are vitepress virtual modules or absolute paths.
      alias: {
        vue: fileURLToPath(new URL("../node_modules/vue", import.meta.url)),
      },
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
        ],
      },
      {
        text: "Operations",
        items: [
          { text: "Authentication", link: "/authentication" },
          { text: "Authorization", link: "/authorization" },
          { text: "Alerting", link: "/alerting" },
          { text: "Kubernetes", link: "/kubernetes" },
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
        ],
      },
      {
        text: "Operations",
        items: [
          { text: "Authentication", link: "/authentication" },
          { text: "Authorization", link: "/authorization" },
          { text: "Alerting", link: "/alerting" },
          { text: "Kubernetes", link: "/kubernetes" },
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
