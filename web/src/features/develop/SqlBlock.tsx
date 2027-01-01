import { useState } from "react";
import { copyToClipboard } from "../../app/clipboard";

/**
 * Compiled SQL result (add-develop-screen design D6): the compile response's
 * SQL with a copy affordance — same copy mechanics as the scaffold's
 * CopyBlock, none of its scaffold-specific wording.
 */
export function SqlBlock({ sql }: { sql: string }) {
  const [status, setStatus] = useState<"idle" | "copied" | "failed">("idle");

  const handleCopy = async () => {
    setStatus((await copyToClipboard(sql)) ? "copied" : "failed");
  };

  return (
    <section
      aria-label="Compiled SQL"
      className="overflow-hidden rounded border border-border bg-surface"
    >
      <div className="flex items-center justify-between gap-3 border-b border-border px-4 py-2">
        <h2 className="text-sm font-semibold">Compiled SQL</h2>
        <button
          type="button"
          onClick={handleCopy}
          className="rounded border border-border bg-surface px-3 py-1 text-sm font-medium hover:bg-surface-alt"
        >
          {status === "copied" ? "Copied" : status === "failed" ? "Copy failed" : "Copy"}
        </button>
      </div>
      <pre className="overflow-x-auto px-4 py-3 text-sm">
        <code>{sql}</code>
      </pre>
    </section>
  );
}
