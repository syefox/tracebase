"use client";

import { FileText, Trash2 } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { DocumentItem } from "@/lib/api";
import { formatBytes, formatDate } from "@/lib/format";

type Props = {
  documents: DocumentItem[];
  onDelete?: (doc: DocumentItem) => void;
  onExtract?: (doc: DocumentItem) => void;
};

export function DocumentsTable({ documents, onDelete, onExtract }: Props) {
  if (documents.length === 0) {
    return (
      <p className="rounded-md border border-dashed p-8 text-center text-sm text-muted-foreground">
        No documents yet. Upload a PDF or Markdown file to get started.
      </p>
    );
  }
  return (
    <Table>
      <TableHeader>
        <TableRow>
          <TableHead>Title</TableHead>
          <TableHead>Type</TableHead>
          <TableHead className="text-right">Pages</TableHead>
          <TableHead className="text-right">Chunks</TableHead>
          <TableHead className="text-right">Size</TableHead>
          <TableHead>SHA-256</TableHead>
          <TableHead>Uploaded</TableHead>
          <TableHead />
        </TableRow>
      </TableHeader>
      <TableBody>
        {documents.map((doc) => (
          <TableRow key={doc.id} data-testid="document-row">
            <TableCell>
              <div className="flex items-center gap-2 font-medium">
                <FileText className="h-4 w-4 text-primary" />
                <span>{doc.title}</span>
              </div>
              <div className="text-xs text-muted-foreground">{doc.filename}</div>
            </TableCell>
            <TableCell>
              <Badge variant="secondary">{doc.mime_type === "application/pdf" ? "PDF" : "Markdown"}</Badge>
            </TableCell>
            <TableCell className="text-right tabular-nums">{doc.page_count}</TableCell>
            <TableCell className="text-right tabular-nums">{doc.chunk_count}</TableCell>
            <TableCell className="text-right tabular-nums">{formatBytes(doc.size_bytes)}</TableCell>
            <TableCell>
              <code className="text-xs text-muted-foreground" title={doc.file_hash}>
                {doc.file_hash.slice(0, 12)}…
              </code>
            </TableCell>
            <TableCell className="text-xs text-muted-foreground">{formatDate(doc.created_at)}</TableCell>
            <TableCell className="text-right">
              <div className="flex justify-end gap-1">
                {onExtract && (
                  <Button variant="outline" size="sm" onClick={() => onExtract(doc)}>
                    Extract
                  </Button>
                )}
                {onDelete && (
                  <Button
                    variant="ghost"
                    size="icon"
                    aria-label={`Delete ${doc.title}`}
                    onClick={() => onDelete(doc)}
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                )}
              </div>
            </TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}
