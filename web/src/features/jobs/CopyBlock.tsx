import { useState } from "react";
import { copyToClipboard } from "../../app/clipboard";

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
