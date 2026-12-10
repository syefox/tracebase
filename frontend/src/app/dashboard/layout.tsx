import { redirect } from "next/navigation";
import type { ReactNode } from "react";

import { signOutAction } from "@/app/actions";
import { HealthIndicator } from "@/components/health-indicator";
import { SidebarNav } from "@/components/sidebar-nav";
import { TokenProvider } from "@/components/token-provider";
import { Button } from "@/components/ui/button";
import { api, ApiError, type Me } from "@/lib/api";
import { auth } from "@/lib/auth";

export default async function DashboardLayout({ children }: { children: ReactNode }) {
  const session = await auth();
  const token = session?.accessToken;
  if (!token) redirect("/login");

  let me: Me;
  try {
    me = await api.me(token);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) redirect("/login");
    throw error;
  }

  return (
    <TokenProvider token={token}>
      <div className="flex min-h-screen">
        <aside className="flex w-60 shrink-0 flex-col gap-6 border-r bg-card/40 p-4">
          <div>
            <p className="text-xs font-semibold uppercase tracking-widest text-primary">Tracebase</p>
            <p className="mt-1 truncate text-sm font-medium" title={me.tenant.name}>
              {me.tenant.name}
            </p>
            <p className="truncate text-xs text-muted-foreground" title={me.user.email}>
              {me.user.email}
            </p>
          </div>
          <SidebarNav />
          <div className="mt-auto flex flex-col gap-3">
            <HealthIndicator />
            <form action={signOutAction}>
              <Button type="submit" variant="outline" size="sm" className="w-full">
                Sign out
              </Button>
            </form>
          </div>
        </aside>
        <main className="flex-1 overflow-x-hidden p-8">{children}</main>
      </div>
    </TokenProvider>
  );
}
