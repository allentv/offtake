import { useState } from "react";

/** Copy `text` to the clipboard. Prefers the async Clipboard API; falls back
 *  to selecting a hidden textarea + execCommand where it is unavailable or
 *  refused (insecure context, jsdom). Resolves false only when both paths
 *  fail, so the control never claims a copy that did not happen. */
async function copyToClipboard(text: string): Promise<boolean> {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to the legacy path.
    }
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  let copied = false;
  try {
    copied = document.execCommand("copy");
  } catch {
    copied = false;
  }
  textarea.remove();
  return copied;
}

/**
 * The scaffold flow's end point (add-job-scaffold): the complete YAML that
 * last validated, with a copy control. Deliberately offers no save — the
 * user copies the text into offtake.jobs.yml for a reviewed PR.
 */
export function CopyBlock({ yaml }: { yaml: string }) {
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");

  const handleCopy = async () => {
    setStatus((await copyToClipboard(yaml)) ? "copied" : "failed");
  };

  return (
    <section
      aria-label="Generated YAML"
      className="overflow-hidden rounded border border-border bg-surface"
    >
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-2">
        <h2 className="text-sm font-semibold">Generated YAML</h2>
        <button
          type="button"
          onClick={handleCopy}
          className="rounded border border-border bg-surface px-3 py-1 text-sm font-medium hover:bg-surface-alt"
        >
          {status === "copied" ? "Copied" : status === "failed" ? "Copy failed" : "Copy"}
        </button>
      </div>
      <pre className="overflow-x-auto px-4 py-3 text-sm">
        <code>{yaml}</code>
      </pre>
      <p className="border-t border-border px-4 py-2 text-xs text-muted">
        Copy this into <code>offtake.jobs.yml</code> in your repository and open a reviewed PR —
        nothing is saved to the server.
      </p>
    </section>
  );
}
