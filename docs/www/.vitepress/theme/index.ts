import DefaultTheme from "vitepress/theme";
import type { Theme } from "vitepress";
import "./custom.css";
import { installMermaidFullscreen } from "./mermaid-fs";

export default {
  extends: DefaultTheme,
  enhanceApp() {
    // Client-only: the viewer decorates diagrams once mermaid renders them.
    if (typeof window !== "undefined") installMermaidFullscreen();
  },
} satisfies Theme;
