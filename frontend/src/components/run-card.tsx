"use client";

import { CheckCircle2, ShieldAlert, XCircle } from "lucide-react";
import { useState } from "react";

import { Badge, type BadgeProps } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import type { RunStatus, WorkflowRun } from "@/lib/api";
import { formatDate } from "@/lib/format";

const STATUS_VARIANT: Record<RunStatus, BadgeProps["variant"]> = {
  running: "secondary",
  pending_approval: "warning",
  approving: "secondary",
  approved: "success",
  rejected: "destructive",
  failed: "destructive",
};

type Props = {
  run: WorkflowRun;
  highlighted?: boolean;
  onDecide?: (run: WorkflowRun, approve: boolean, note: string) => Promise<void>;
};

export function RunCard({ run, highlighted, onDecide }: Props) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState<"approve" | "reject" | null>(null);
  const result = run.final_result ?? run.proposed_result;
  const pending = run.status === "pending_approval";

  async function decide(approve: boolean) {
    if (!onDecide) return;
    setBusy(approve ? "approve" : "reject");
    try {
      await onDecide(run, approve, note);
    } finally {
      setBusy(null);
    }
  }

  return (
    <Card className={highlighted ? "border-primary" : undefined} data-testid="run-card">
      <CardHeader>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-base">{run.document_title ?? run.document_id}</CardTitle>
          <div className="flex items-center gap-2">
            <Badge variant="outline">{run.source.toUpperCase()}</Badge>
            {run.route && <Badge variant="secondary">{run.route}</Badge>}
            <Badge variant={STATUS_VARIANT[run.status]}>{run.status.replace("_", " ")}</Badge>
          </div>
        </div>
        <CardDescription>
          {run.instruction} · started {formatDate(run.created_at)}
          {run.decided_at && ` · decided ${formatDate(run.decided_at)}`}
        </CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4">
        {run.error && <p className="text-sm text-red-400">{run.error}</p>}
        {run.verification && (
          <div className="flex items-center gap-2 text-sm">
            {run.verification.passed ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
            ) : (
              <ShieldAlert className="h-4 w-4 text-amber-400" />
            )}
            <span>
              Verifier: {Math.round(run.verification.grounded_ratio * 100)}% of fields grounded in the source
              {run.verification.issues.length > 0 && ` · ${run.verification.issues.join("; ")}`}
            </span>
          </div>
        )}
        {result && result.fields.length > 0 && (
          <div className="overflow-hidden rounded-md border">
            <table className="w-full text-sm">
              <thead className="bg-muted/40 text-left text-muted-foreground">
                <tr>
                  <th className="px-3 py-2 font-medium">Field</th>
                  <th className="px-3 py-2 font-medium">Value</th>
                  <th className="px-3 py-2 font-medium">Evidence</th>
                </tr>
              </thead>
              <tbody>
                {result.fields.map((f) => (
                  <tr key={f.name} className="border-t align-top">
                    <td className="px-3 py-2 font-mono text-xs">{f.name}</td>
                    <td className="px-3 py-2 font-medium">
                      {f.value}
                      {f.verified === false && <XCircle className="ml-1 inline h-3 w-3 text-red-400" />}
                    </td>
                    <td className="px-3 py-2 text-xs text-muted-foreground">
                      “{f.quote}” <span className="text-primary">[{result.title}, p. {f.page}]</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {run.decision_note && <p className="text-sm text-muted-foreground">Note: {run.decision_note}</p>}
        {pending && onDecide && (
          <div className="flex flex-wrap items-center gap-2 border-t pt-4">
            <Input
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder="Optional review note"
              className="max-w-sm"
              maxLength={1000}
            />
            <Button disabled={busy !== null} onClick={() => void decide(true)}>
              {busy === "approve" ? "Committing…" : "Approve & commit"}
            </Button>
            <Button variant="destructive" disabled={busy !== null} onClick={() => void decide(false)}>
              {busy === "reject" ? "Rejecting…" : "Reject"}
            </Button>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
