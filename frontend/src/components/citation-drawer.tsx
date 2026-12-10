"use client";

import { useEffect, useState } from "react";

import { useAccessToken } from "@/components/token-provider";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetTitle } from "@/components/ui/sheet";
import { api, type Citation, type DocumentPage } from "@/lib/api";

type Props = { citation: Citation | null; onClose: () => void };

export function CitationDrawer({ citation, onClose }: Props) {
  const token = useAccessToken();
  const [page, setPage] = useState<number | null>(null);
  const [data, setData] = useState<DocumentPage | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setPage(citation?.page ?? null);
  }, [citation]);

  useEffect(() => {
    if (!citation || page === null) return;
    let active = true;
    setData(null);
    setError(null);
    api
      .getPage(token, citation.document_id, page)
      .then((d) => active && setData(d))
      .catch((e: unknown) => active && setError(e instanceof Error ? e.message : "Failed to load page"));
    return () => {
      active = false;
    };
  }, [citation, page, token]);

  return (
    <Sheet open={citation !== null} onOpenChange={(open) => !open && onClose()}>
      <SheetContent>
        <SheetTitle>{citation?.title}</SheetTitle>
        <SheetDescription>
          Page {page} {data ? `of ${data.page_count}` : ""} · source text as indexed
        </SheetDescription>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" disabled={!page || page <= 1} onClick={() => setPage((p) => (p ?? 2) - 1)}>
            Previous page
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={!data || (page ?? 0) >= data.page_count}
            onClick={() => setPage((p) => (p ?? 0) + 1)}
          >
            Next page
          </Button>
        </div>
        <div className="flex-1 space-y-4 overflow-y-auto pr-2">
          {error && <p className="text-sm text-red-400">{error}</p>}
          {!data && !error && <p className="text-sm text-muted-foreground">Loading…</p>}
          {data?.chunks.map((chunk) => (
            <div
              key={chunk.id}
              className={
                chunk.id === citation?.chunk_id
                  ? "rounded-md border border-primary/60 bg-primary/10 p-3"
                  : "rounded-md border p-3"
              }
            >
              {chunk.section && <p className="mb-1 text-xs font-semibold text-primary">{chunk.section}</p>}
              <p className="whitespace-pre-wrap text-sm leading-relaxed">{chunk.content}</p>
            </div>
          ))}
          {data && data.chunks.length === 0 && <p className="text-sm text-muted-foreground">No text on this page.</p>}
        </div>
      </SheetContent>
    </Sheet>
  );
}
