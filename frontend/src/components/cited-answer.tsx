"use client";

import { Fragment } from "react";

import type { Citation } from "@/lib/api";

const CITATION_RE = /\[([^[\]]+?), p\. ?(\d+)\]/g;

type Props = {
  text: string;
  citations: Citation[];
  onOpen: (citation: Citation) => void;
};

/** Renders an answer, turning each [Title, p. X] into a button that opens the source page. */
export function CitedAnswer({ text, citations, onOpen }: Props) {
  const parts: Array<string | { label: string; citation: Citation | undefined }> = [];
  let last = 0;
  for (const match of text.matchAll(CITATION_RE)) {
    const index = match.index ?? 0;
    if (index > last) parts.push(text.slice(last, index));
    const title = match[1]?.trim().toLowerCase();
    const page = Number(match[2]);
    parts.push({
      label: match[0],
      citation: citations.find((c) => c.title.toLowerCase() === title && c.page === page),
    });
    last = index + match[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));

  return (
    <p className="whitespace-pre-wrap leading-relaxed">
      {parts.map((part, i) =>
        typeof part === "string" ? (
          <Fragment key={i}>{part}</Fragment>
        ) : part.citation ? (
          <button
            key={i}
            type="button"
            onClick={() => part.citation && onOpen(part.citation)}
            className="mx-0.5 rounded bg-primary/15 px-1.5 py-0.5 text-xs font-medium text-primary hover:bg-primary/25"
          >
            {part.label}
          </button>
        ) : (
          <span key={i} className="text-xs text-muted-foreground">
            {part.label}
          </span>
        ),
      )}
    </p>
  );
}
