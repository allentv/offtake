/**
 * Full-screen viewer for rendered mermaid diagrams.
 *
 * vitepress-plugin-mermaid renders each ```mermaid block as a bare
 * `div.mermaid > svg` with no zoom or expand affordance, so this decorates
 * each rendered diagram with an expand button and clones its SVG into a
 * fixed overlay. One delegated MutationObserver covers client-side
 * navigation and mermaid's async render; decoration is idempotent.
 */

const DECORATED = "data-fs-decorated";

const EXPAND_ICON =
  '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" ' +
  'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M6 2H2v4"/><path d="M10 2h4v4"/><path d="M10 14h4v-4"/><path d="M6 14H2v-4"/></svg>';

const CLOSE_ICON =
  '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" ' +
  'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M4 4l8 8M12 4l-8 8"/></svg>';

let overlay: HTMLDivElement;
let stage: HTMLDivElement;
let opener: HTMLElement | null = null;

function ensureOverlay(): void {
  if (overlay) return;
  overlay = document.createElement("div");
  overlay.className = "mermaid-fs-overlay";
  overlay.hidden = true;
  overlay.setAttribute("role", "dialog");
  overlay.setAttribute("aria-modal", "true");
  overlay.setAttribute("aria-label", "Diagram full screen");

  stage = document.createElement("div");
  stage.className = "mermaid-fs-stage";
  overlay.append(stage);

  const close = document.createElement("button");
  close.type = "button";
  close.className = "mermaid-fs-close";
  close.setAttribute("aria-label", "Close full screen");
  close.innerHTML = CLOSE_ICON;
  close.addEventListener("click", closeOverlay);
  overlay.append(close);

  // Backdrop click closes; clicks on the diagram itself do not.
  overlay.addEventListener("click", (event) => {
    if (event.target === overlay) closeOverlay();
  });

  document.body.append(overlay);
}

function onKeyDown(event: KeyboardEvent) {
  if (event.key === "Escape") closeOverlay();
}

function openOverlay(figure: HTMLElement, button: HTMLButtonElement) {
  const svg = figure.querySelector("svg");
  if (!svg) return;
  ensureOverlay();

  const clone = svg.cloneNode(true) as SVGSVGElement;
  clone.removeAttribute("width");
  clone.removeAttribute("height");
  clone.style.margin = "0";
  if (clone.hasAttribute("viewBox")) {
    // viewBox + preserveAspectRatio letterbox the diagram to the viewport.
    clone.style.width = "100%";
    clone.style.height = "100%";
    clone.style.maxWidth = "none";
    clone.style.maxHeight = "none";
  } else {
    clone.style.maxWidth = "100%";
    clone.style.maxHeight = "100%";
  }
  stage.replaceChildren(clone);

  // Restore focus to the button that opened the viewer: activeElement at
  // click time is unreliable (buttons do not always take focus on click).
  opener = button;
  overlay.hidden = false;
  document.body.style.overflow = "hidden";
  window.addEventListener("keydown", onKeyDown);
  window.addEventListener("popstate", closeOverlay);
  (overlay.querySelector(".mermaid-fs-close") as HTMLButtonElement).focus();
}

function closeOverlay() {
  if (!overlay || overlay.hidden) return;
  overlay.hidden = true;
  document.body.style.overflow = "";
  window.removeEventListener("keydown", onKeyDown);
  window.removeEventListener("popstate", closeOverlay);
  opener?.focus();
  opener = null;
}

function decorate(root: ParentNode) {
  for (const el of root.querySelectorAll<HTMLElement>(`div.mermaid:not([${DECORATED}])`)) {
    // Not rendered yet — the observer sees the svg insert and retries.
    if (!el.querySelector("svg")) continue;
    el.setAttribute(DECORATED, "");
    el.classList.add("mermaid-figure");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "mermaid-fs-btn";
    button.setAttribute("aria-label", "View diagram full screen");
    button.title = "Full screen";
    button.innerHTML = EXPAND_ICON;
    button.addEventListener("click", () => openOverlay(el, button));
    el.append(button);
  }
}

let installed = false;

export function installMermaidFullscreen() {
  if (installed || typeof document === "undefined") return;
  installed = true;
  decorate(document);
  new MutationObserver(() => decorate(document)).observe(document.body, {
    childList: true,
    subtree: true,
  });
}