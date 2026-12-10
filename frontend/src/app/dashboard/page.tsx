"use client";

import { Upload } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";

import { DocumentsTable } from "@/components/documents-table";
import { useAccessToken } from "@/components/token-provider";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { api, ApiError, type DocumentItem } from "@/lib/api";
import { cn } from "@/lib/utils";

type Notice = { kind: "ok" | "info" | "error"; text: string };

export default function DocumentsPage() {
  const token = useAccessToken();
  const router = useRouter();
  const [documents, setDocuments] = useState<DocumentItem[] | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  const refresh = useCallback(async () => {
    try {
      setDocuments(await api.listDocuments(token));
    } catch (e) {
      setNotice({ kind: "error", text: e instanceof Error ? e.message : "Failed to load documents" });
    }
  }, [token]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function upload(files: FileList | File[]) {
    setBusy(true);
    setNotice(null);
    const messages: string[] = [];
    let failed = false;
    for (const file of Array.from(files)) {
      try {
        const res = await api.uploadDocument(token, file);
        messages.push(
          res.duplicate
            ? `“${file.name}” is identical to “${res.document.title}”; reused the existing record.`
            : `Indexed “${res.document.title}”: ${res.document.page_count} pages, ${res.document.chunk_count} chunks.`,
        );
      } catch (e) {
        failed = true;
        messages.push(`${file.name}: ${e instanceof ApiError ? e.message : "upload failed"}`);
      }
    }
    setNotice({ kind: failed ? "error" : "ok", text: messages.join(" ") });
    setBusy(false);
    await refresh();
  }

  async function remove(doc: DocumentItem) {
    if (!window.confirm(`Delete “${doc.title}” and all of its chunks?`)) return;
    await api.deleteDocument(token, doc.id);
    await refresh();
  }

  async function extract(doc: DocumentItem) {
    setNotice({ kind: "info", text: `Running extraction on “${doc.title}”…` });
    try {
      await api.createRun(token, doc.id, "Extract the key facts, parties, dates and amounts.");
      router.push("/dashboard/approvals");
    } catch (e) {
      setNotice({ kind: "error", text: e instanceof Error ? e.message : "Extraction failed" });
    }
  }

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold">Documents</h1>
        <p className="text-sm text-muted-foreground">
          Uploads are deduplicated by SHA-256 within your workspace, split into page-aware chunks, and
          indexed for vector and full-text search.
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>Upload</CardTitle>
          <CardDescription>PDF, Markdown or plain text, up to 20 MB.</CardDescription>
        </CardHeader>
        <CardContent>
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setDragging(true);
            }}
            onDragLeave={() => setDragging(false)}
            onDrop={(e) => {
              e.preventDefault();
              setDragging(false);
              if (e.dataTransfer.files.length) void upload(e.dataTransfer.files);
            }}
            className={cn(
              "flex flex-col items-center gap-3 rounded-lg border-2 border-dashed p-8 text-center transition-colors",
              dragging && "border-primary bg-primary/5",
            )}
          >
            <Upload className="h-6 w-6 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">Drag files here, or</p>
            <Button disabled={busy} onClick={() => inputRef.current?.click()}>
              {busy ? "Indexing…" : "Choose files"}
            </Button>
            <input
              ref={inputRef}
              type="file"
              multiple
              accept=".pdf,.md,.markdown,.txt"
              className="hidden"
              data-testid="file-input"
              onChange={(e) => {
                if (e.target.files?.length) void upload(e.target.files);
                e.target.value = "";
              }}
            />
          </div>
          {notice && (
            <p
              role="status"
              className={cn(
                "mt-3 text-sm",
                notice.kind === "error" ? "text-red-400" : notice.kind === "ok" ? "text-emerald-400" : "text-muted-foreground",
              )}
            >
              {notice.text}
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Library</CardTitle>
        </CardHeader>
        <CardContent>
          {documents === null ? (
            <p className="text-sm text-muted-foreground">Loading…</p>
          ) : (
            <DocumentsTable documents={documents} onDelete={remove} onExtract={extract} />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
