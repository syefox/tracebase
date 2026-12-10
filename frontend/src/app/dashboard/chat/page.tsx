"use client";

import { Send, ShieldAlert } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";

import { CitationDrawer } from "@/components/citation-drawer";
import { CitedAnswer } from "@/components/cited-answer";
import { useAccessToken } from "@/components/token-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";
import { streamChat, type Citation, type RouteInfo } from "@/lib/api";

type Turn = {
  id: number;
  question: string;
  answer: string;
  citations: Citation[];
  abstained: boolean;
  route: RouteInfo | null;
  topScore: number | null;
  latencyMs: number | null;
  status: "streaming" | "done" | "error";
};

const SUGGESTIONS = [
  "How many days of paid annual leave do employees get?",
  "What are the payment terms for invoices?",
  "Who is the CEO of a company not in my documents?",
];

export default function ChatPage() {
  const token = useAccessToken();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [open, setOpen] = useState<Citation | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const busy = turns.some((t) => t.status === "streaming");

  function update(id: number, patch: Partial<Turn> | ((t: Turn) => Partial<Turn>)) {
    setTurns((prev) =>
      prev.map((t) => (t.id === id ? { ...t, ...(typeof patch === "function" ? patch(t) : patch) } : t)),
    );
  }

  async function ask(q: string) {
    const text = q.trim();
    if (!text || busy) return;
    const id = Date.now();
    setQuestion("");
    setTurns((prev) => [
      ...prev,
      {
        id,
        question: text,
        answer: "",
        citations: [],
        abstained: false,
        route: null,
        topScore: null,
        latencyMs: null,
        status: "streaming",
      },
    ]);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      for await (const evt of streamChat(token, text, controller.signal)) {
        if (evt.event === "meta") update(id, { route: evt.data.route, topScore: evt.data.top_score });
        else if (evt.event === "citations") update(id, { citations: evt.data });
        else if (evt.event === "token") update(id, (t) => ({ answer: t.answer + evt.data.text }));
        else if (evt.event === "done")
          update(id, {
            answer: evt.data.answer,
            citations: evt.data.citations,
            abstained: evt.data.abstained,
            latencyMs: evt.data.latency_ms,
            status: "done",
          });
        else if (evt.event === "error") update(id, { answer: evt.data.detail, status: "error" });
      }
      update(id, (t) => (t.status === "streaming" ? { status: "done" } : {}));
    } catch (e) {
      update(id, { answer: e instanceof Error ? e.message : "Request failed", status: "error" });
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void ask(question);
  }

  return (
    <div className="mx-auto flex max-w-3xl flex-col gap-6">
      <div>
        <h1 className="text-2xl font-semibold">Cited chat</h1>
        <p className="text-sm text-muted-foreground">
          Answers come only from your workspace&apos;s documents, with a clickable [Title, p. X] citation for
          every claim. If the evidence is too weak, Tracebase abstains instead of guessing.
        </p>
      </div>

      {turns.length === 0 && (
        <div className="flex flex-wrap gap-2">
          {SUGGESTIONS.map((s) => (
            <Button key={s} variant="outline" size="sm" onClick={() => void ask(s)}>
              {s}
            </Button>
          ))}
        </div>
      )}

      <div className="flex flex-col gap-4">
        {turns.map((t) => (
          <div key={t.id} className="flex flex-col gap-2">
            <div className="self-end rounded-lg bg-primary/15 px-4 py-2 text-sm">{t.question}</div>
            <Card>
              <CardContent className="flex flex-col gap-3 pt-5">
                {t.abstained ? (
                  <div className="flex items-start gap-2 text-amber-400">
                    <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0" />
                    <p>{t.answer}</p>
                  </div>
                ) : t.status === "error" ? (
                  <p className="text-red-400">{t.answer}</p>
                ) : (
                  <CitedAnswer text={t.answer || "…"} citations={t.citations} onOpen={setOpen} />
                )}
                <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                  {t.route && (
                    <Badge variant="secondary">
                      {t.route.provider} · {t.route.model} · {t.route.tier}
                    </Badge>
                  )}
                  {t.topScore !== null && <span>top relevance {t.topScore.toFixed(2)}</span>}
                  {t.latencyMs !== null && <span>{t.latencyMs} ms</span>}
                  {t.status === "streaming" && <span className="animate-pulse">streaming…</span>}
                </div>
                {!t.abstained && t.status === "done" && t.citations.length > 0 && (
                  <div className="flex flex-wrap gap-2 border-t pt-3">
                    <span className="text-xs text-muted-foreground">Sources:</span>
                    {t.citations.map((c) => (
                      <button
                        key={`${c.document_id}-${c.page}`}
                        type="button"
                        onClick={() => setOpen(c)}
                        className="rounded border px-2 py-0.5 text-xs hover:bg-accent"
                      >
                        {c.ref}
                      </button>
                    ))}
                  </div>
                )}
              </CardContent>
            </Card>
          </div>
        ))}
      </div>

      <form onSubmit={onSubmit} className="sticky bottom-4 flex gap-2 rounded-lg border bg-background p-2">
        <Textarea
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void ask(question);
            }
          }}
          placeholder="Ask a question about your documents…"
          className="min-h-[44px] resize-none border-0 focus-visible:ring-0"
          maxLength={2000}
        />
        <Button type="submit" size="icon" disabled={busy || !question.trim()} aria-label="Send">
          <Send className="h-4 w-4" />
        </Button>
      </form>

      <CitationDrawer citation={open} onClose={() => setOpen(null)} />
    </div>
  );
}
