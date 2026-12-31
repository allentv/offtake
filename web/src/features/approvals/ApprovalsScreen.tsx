import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { apiPost } from "../../app/api";
import { DataTable, type Column } from "../../app/DataTable";
import { EmptyState } from "../../app/EmptyState";
import { ErrorNotice } from "../../app/ErrorNotice";
import { useApi } from "../../app/useApi";
import { formatTimestamp, runSlug } from "../runs/format";

export interface ApplyRequest {
  run_id: string;
  job: string;
  status: string;
  requester: string;
  requested_at: string;
  approver: string | null;
  decided_at: string | null;
  reason: string | null;
}

interface ApplyRequestsResponse {
  apply_requests: ApplyRequest[];
}

type Decision = "approve" | "reject";

/**
 * Approvals screen (add-prod-apply-approval design D7): the pending
 * apply-request list with per-row Approve / Reject-with-reason actions.
 * A decided request leaves the list only after its POST answers 200 (the
 * refetch drops it server-side); a failed decision keeps the row and
 * surfaces a retriable notice — the request itself is the retry.
 */
export default function ApprovalsScreen() {
  const { data, error, loading, reload } = useApi<ApplyRequestsResponse>(
    "/api/apply-requests",
  );
  // Row whose reject-reason form is open, plus its in-flight value.
  const [rejecting, setRejecting] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [failed, setFailed] = useState<{
    request: ApplyRequest;
    action: Decision;
    reason?: string;
    message: string;
  } | null>(null);

  const decide = async (
    request: ApplyRequest,
    action: Decision,
    rejectReason?: string,
  ): Promise<void> => {
    if (busy !== null) return;
    setBusy(request.run_id);
    setFailed(null);
    try {
      await apiPost(
        `/api/apply-requests/${encodeURIComponent(request.run_id)}/${action}`,
        action === "reject" && rejectReason ? { reason: rejectReason } : undefined,
      );
      setRejecting(null);
      setReason("");
      reload(); // the decided record is no longer pending — it leaves the list
    } catch (caught: unknown) {
      setFailed({
        request,
        action,
        reason: rejectReason,
        message: caught instanceof Error ? caught.message : String(caught),
      });
      setRejecting(null);
      setReason("");
    } finally {
      setBusy(null);
    }
  };

  const columns = useMemo<Column<ApplyRequest>[]>(
    () => [
      {
        key: "job",
        header: "Job",
        render: (entry) => (
          <Link
            to={`/jobs/${encodeURIComponent(entry.job)}`}
            className="text-accent hover:underline"
          >
            {entry.job}
          </Link>
        ),
      },
      {
        key: "run",
        header: "Run",
        render: (entry) => (
          <Link
            to={`/runs/${encodeURIComponent(entry.run_id)}`}
            className="text-accent hover:underline"
            title={entry.run_id}
            aria-label={entry.run_id}
          >
            {runSlug(entry.run_id)}
          </Link>
        ),
      },
      { key: "requester", header: "Requester", render: (entry) => entry.requester },
      {
        key: "requested",
        header: "Requested",
        sortable: true,
        sortValue: (entry) => entry.requested_at,
        render: (entry) => formatTimestamp(entry.requested_at),
      },
      {
        key: "actions",
        header: "Actions",
        render: (entry) => {
          if (rejecting === entry.run_id) {
            return (
              <span className="inline-flex flex-wrap items-center gap-2 text-xs">
                <input
                  type="text"
                  value={reason}
                  onChange={(event) => setReason(event.target.value)}
                  placeholder="Reason (optional)"
                  aria-label={`Reject reason for ${entry.run_id}`}
                  className="w-40 rounded border border-border bg-surface px-2 py-1"
                  autoFocus
                />
                <button
                  type="button"
                  disabled={busy === entry.run_id}
                  onClick={() => void decide(entry, "reject", reason.trim() || undefined)}
                  className="rounded border border-border px-2 py-1 font-medium text-red-700 hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {busy === entry.run_id ? "Rejecting…" : "Confirm reject"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setRejecting(null);
                    setReason("");
                  }}
                  className="rounded border border-border px-2 py-1 font-medium hover:bg-surface-alt"
                >
                  Cancel
                </button>
              </span>
            );
          }
          return (
            <span className="inline-flex flex-wrap items-center gap-2 text-xs">
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => void decide(entry, "approve")}
                className="rounded bg-accent px-2 py-1 font-medium text-white disabled:cursor-not-allowed disabled:opacity-40"
              >
                {busy === entry.run_id ? "Approving…" : "Approve"}
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => {
                  setRejecting(entry.run_id);
                  setReason("");
                }}
                className="rounded border border-border px-2 py-1 font-medium hover:bg-surface-alt disabled:cursor-not-allowed disabled:opacity-40"
              >
                Reject
              </button>
            </span>
          );
        },
      },
    ],
    [busy, rejecting, reason],
  );

  if (error) return <ErrorNotice message={error} onRetry={reload} />;
  if (loading && !data) return <p className="text-sm text-muted">Loading approvals…</p>;

  const requests = data?.apply_requests ?? [];

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Approvals</h1>
      <p className="text-sm text-muted">
        Apply runs wait here until an admin approves or rejects them; approved runs enter the
        production apply queue.
      </p>
      {failed !== null ? (
        <ErrorNotice
          title={`Couldn’t ${failed.action} ${failed.request.run_id}:`}
          message={failed.message}
          onRetry={() => void decide(failed.request, failed.action, failed.reason)}
        />
      ) : null}
      {requests.length === 0 ? (
        <EmptyState
          title="No pending approvals"
          hint="Triggered and scheduled apply runs appear here while they wait for a decision."
        />
      ) : (
        <DataTable
          caption="Pending apply requests"
          columns={columns}
          rows={requests}
          rowKey={(entry) => entry.run_id}
        />
      )}
    </div>
  );
}
