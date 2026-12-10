import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { CitedAnswer } from "@/components/cited-answer";
import { DocumentsTable } from "@/components/documents-table";
import { parseSseBuffer, type Citation, type DocumentItem } from "@/lib/api";
import { formatBytes } from "@/lib/format";

const doc: DocumentItem = {
  id: "11111111-1111-1111-1111-111111111111",
  title: "Orion Employee Handbook",
  filename: "orion-handbook.md",
  mime_type: "text/markdown",
  file_hash: "a".repeat(64),
  size_bytes: 2048,
  page_count: 3,
  chunk_count: 5,
  status: "ready",
  created_at: "2026-12-10T10:00:00Z",
};

const citation: Citation = {
  ref: "[Orion Employee Handbook, p. 2]",
  document_id: doc.id,
  title: doc.title,
  page: 2,
  chunk_id: "22222222-2222-2222-2222-222222222222",
  score: 0.91,
  snippet: "Full-time employees accrue 25 days…",
};

describe("DocumentsTable", () => {
  it("renders an empty state", () => {
    render(<DocumentsTable documents={[]} />);
    expect(screen.getByText(/No documents yet/)).toBeInTheDocument();
  });

  it("renders one row per document with page and chunk counts", () => {
    render(<DocumentsTable documents={[doc, { ...doc, id: "x", title: "Second", mime_type: "application/pdf" }]} />);
    expect(screen.getAllByTestId("document-row")).toHaveLength(2);
    expect(screen.getByText("Orion Employee Handbook")).toBeInTheDocument();
    expect(screen.getByText("PDF")).toBeInTheDocument();
    expect(screen.getAllByText("2.0 KB")).toHaveLength(2);
  });

  it("fires delete and extract callbacks", () => {
    const onDelete = vi.fn();
    const onExtract = vi.fn();
    render(<DocumentsTable documents={[doc]} onDelete={onDelete} onExtract={onExtract} />);
    fireEvent.click(screen.getByLabelText(`Delete ${doc.title}`));
    fireEvent.click(screen.getByText("Extract"));
    expect(onDelete).toHaveBeenCalledWith(doc);
    expect(onExtract).toHaveBeenCalledWith(doc);
  });
});

describe("CitedAnswer", () => {
  it("turns valid citations into clickable buttons", () => {
    const onOpen = vi.fn();
    render(
      <CitedAnswer
        text="Employees accrue 25 days [Orion Employee Handbook, p. 2]. Unknown [Other Doc, p. 9]."
        citations={[citation]}
        onOpen={onOpen}
      />,
    );
    const button = screen.getByRole("button", { name: "[Orion Employee Handbook, p. 2]" });
    fireEvent.click(button);
    expect(onOpen).toHaveBeenCalledWith(citation);
    expect(screen.queryByRole("button", { name: "[Other Doc, p. 9]" })).toBeNull();
  });
});

describe("parseSseBuffer", () => {
  it("parses complete frames and keeps the partial tail", () => {
    const buf =
      'event: meta\ndata: {"route":{"provider":"mock","model":"m","tier":"compact"},"abstained":false,"top_score":0.9}\n\n' +
      'event: token\ndata: {"text":"Hello "}\n\n' +
      'event: token\ndata: {"te';
    const { events, rest } = parseSseBuffer(buf);
    expect(events.map((e) => e.event)).toEqual(["meta", "token"]);
    expect(rest).toBe('event: token\ndata: {"te');
  });
});

describe("formatBytes", () => {
  it("formats sizes", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MB");
  });
});

describe("RunCard", () => {
  const run = {
    id: "r1",
    document_id: doc.id,
    document_title: "Northwind MSA",
    status: "pending_approval" as const,
    source: "mcp" as const,
    instruction: "Extract terms",
    route: "contract",
    proposed_result: {
      document_type: "contract",
      title: "Northwind MSA",
      summary: "",
      fields: [{ name: "payment_terms", value: "45 days", page: 2, quote: "Invoices are payable within 45 days.", verified: true }],
    },
    verification: { passed: true, grounded_ratio: 1, issues: [] },
    final_result: null,
    error: null,
    created_at: "2026-12-10T10:00:00Z",
    decided_at: null,
    decision_note: null,
  };

  it("shows grounded fields and approve/reject only while pending", async () => {
    const { RunCard } = await import("@/components/run-card");
    const onDecide = vi.fn().mockResolvedValue(undefined);
    const { rerender } = render(<RunCard run={run} onDecide={onDecide} />);
    expect(screen.getByText("45 days")).toBeInTheDocument();
    expect(screen.getByText(/100% of fields grounded/)).toBeInTheDocument();
    fireEvent.click(screen.getByText("Approve & commit"));
    expect(onDecide).toHaveBeenCalledWith(run, true, "");
    rerender(<RunCard run={{ ...run, status: "approved" }} onDecide={onDecide} />);
    expect(screen.queryByText("Approve & commit")).toBeNull();
  });
});
