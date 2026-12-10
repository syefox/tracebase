export const dynamic = "force-dynamic";

import Link from "next/link";

import { demoLoginAction, oauthLoginAction } from "@/app/actions";
import { AuthForms } from "@/components/auth-forms";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { oauthProviders } from "@/lib/auth";

export default function LoginPage() {
  return (
    <main className="mx-auto flex min-h-screen max-w-md flex-col justify-center gap-6 px-6">
      <Link href="/" className="text-sm text-muted-foreground hover:text-foreground">
        ← Tracebase
      </Link>
      <Card>
        <CardHeader>
          <CardTitle>Sign in</CardTitle>
          <CardDescription>Each workspace is an isolated tenant.</CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          <AuthForms />
          <div className="flex flex-col gap-2 border-t pt-4">
            <form action={demoLoginAction}>
              <Button type="submit" variant="secondary" className="w-full">
                Quick login (demo workspace)
              </Button>
            </form>
            {oauthProviders.map((p) => (
              <form key={p.id} action={oauthLoginAction.bind(null, p.id)}>
                <Button type="submit" variant="outline" className="w-full">
                  Continue with {p.name}
                </Button>
              </form>
            ))}
          </div>
        </CardContent>
      </Card>
    </main>
  );
}
