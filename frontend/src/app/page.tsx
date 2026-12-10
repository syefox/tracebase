import Link from "next/link";

import { demoLoginAction } from "@/app/actions";
import { HealthIndicator } from "@/components/health-indicator";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

const features = [
  {
    title: "Cited hybrid RAG",
    body: "pgvector + Postgres full-text search fused with RRF, reranked, and answered with [Title, p. X] citations — or a hard abstention.",
  },
  {
    title: "Human-in-the-loop agents",
    body: "A LangGraph extractor checkpoints to Postgres and pauses before any database write until a person approves it.",
  },
  {
    title: "Strict multi-tenancy",
    body: "Every row carries tenant_id, and every query is scoped by the tenant in your verified JWT. Never by request input.",
  },
  {
    title: "MCP-native",
    body: "A Streamable HTTP MCP server exposes tenant-scoped documents and a validated extraction tool to any MCP client.",
  },
];

export default function HomePage() {
  return (
    <main className="mx-auto flex max-w-5xl flex-col gap-10 px-6 py-16">
      <header className="flex flex-col gap-4">
        <span className="text-xs font-semibold uppercase tracking-widest text-primary">Tracebase</span>
        <h1 className="text-4xl font-bold tracking-tight">
          Multi-tenant cited RAG &amp; agentic document operations
        </h1>
        <p className="max-w-2xl text-muted-foreground">
          Upload PDFs and Markdown, ask questions with verifiable page-level citations, and run
          structured extractions that wait for human approval before touching your database.
        </p>
        <HealthIndicator />
        <div className="flex flex-wrap gap-3">
          <form action={demoLoginAction}>
            <Button type="submit" size="lg">
              Quick login (demo workspace)
            </Button>
          </form>
          <Button asChild variant="outline" size="lg">
            <Link href="/login">Sign in or create a workspace</Link>
          </Button>
        </div>
      </header>
      <section className="grid gap-4 sm:grid-cols-2">
        {features.map((f) => (
          <Card key={f.title}>
            <CardHeader>
              <CardTitle>{f.title}</CardTitle>
              <CardDescription>{f.body}</CardDescription>
            </CardHeader>
            <CardContent />
          </Card>
        ))}
      </section>
    </main>
  );
}
