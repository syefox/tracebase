"use client";

import { useEffect, useState } from "react";

import { api, type Health } from "@/lib/api";
import { cn } from "@/lib/utils";

export function HealthIndicator() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const check = () =>
      api
        .health()
        .then((h) => active && (setHealth(h), setError(null)))
        .catch((e: unknown) => active && setError(e instanceof Error ? e.message : "unreachable"));
    void check();
    const id = setInterval(check, 15000);
    return () => {
      active = false;
      clearInterval(id);
    };
  }, []);

  const ok = health?.status === "ok" && !error;
  return (
    <div className="flex items-center gap-2 text-sm" data-testid="health-indicator">
      <span
        className={cn(
          "h-2.5 w-2.5 rounded-full",
          ok ? "bg-emerald-400" : error ? "bg-red-400" : "animate-pulse bg-amber-400",
        )}
      />
      {error ? (
        <span className="text-red-400">Backend unreachable ({error})</span>
      ) : health ? (
        <span className="text-muted-foreground">
          API <strong className="text-foreground">{health.status}</strong> · Database{" "}
          <strong className="text-foreground">{health.database}</strong>
        </span>
      ) : (
        <span className="text-muted-foreground">Checking backend…</span>
      )}
    </div>
  );
}
