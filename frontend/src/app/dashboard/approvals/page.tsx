"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import { RunCard } from "@/components/run-card";
import { useAccessToken } from "@/components/token-provider";
import { Button } from "@/components/ui/button";
import { api, type RunStatus, type WorkflowRun } from "@/lib/api";

const FILTERS: Array<{ label: string; value: RunStatus | undefined }> = [
  { label: "Pending", value: "pending_approval" },
  { label: "Approved", value: "approved" },
  { label: "Rejected", value: "rejected" },
  { label: "Failed", value: "failed" },
  { label: "All", value: undefined },
];

function Approvals() {
  const token = useAccessToken();
  const highlight = useSearchParams().get("run");
  const [filter, setFilter] = useState<RunStatus | undefined>("pending_approval");
  const [runs, setRuns] = useState<WorkflowRun[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setRuns(await api.listRuns(token, filter));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load runs");
    }
  }, [token, filter]);

  useEffect(() => {
    void refresh();
    const id = setInterval(() => void refresh(), 10000);
    return () => clearInterval(id);
  }, [refresh]);

  async function decide(run: WorkflowRun, approve: boolean, note: string) {
    try {
      if (approve) await api.approveRun(token, run.id, note || undefined);
      else await api.rejectRun(token, run.id, note || undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Decision failed");
    }
    await refresh();
  }

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold">Approvals</h1>
        <p className="text-sm text-muted-foreground">
          Extraction runs (from the UI or MCP clients) pause at a LangGraph checkpoint before writing
          anything. Review the grounded fields, then approve to commit or reject to discard.
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        {FILTERS.map((f) => (
          <Button
            key={f.label}
            size="sm"
            variant={filter === f.value ? "default" : "outline"}
            onClick={() => setFilter(f.value)}
          >
            {f.label}
          </Button>
        ))}
      </div>
      {error && <p className="text-sm text-red-400">{error}</p>}
      {runs === null ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : runs.length === 0 ? (
        <p className="rounded-md border border-dashed p-8 text-center text-sm text-muted-foreground">
          Nothing here. Start an extraction from the Documents page or via the MCP tool
          <code className="mx-1">create_extraction_task</code>.
        </p>
      ) : (
        runs.map((run) => (
          <RunCard key={run.id} run={run} highlighted={run.id === highlight} onDecide={decide} />
        ))
      )}
    </div>
  );
}

export default function ApprovalsPage() {
  return (
    <Suspense fallback={<p className="text-sm text-muted-foreground">Loading…</p>}>
      <Approvals />
    </Suspense>
  );
}
