"use client";

import { useActionState, useState } from "react";

import { loginAction, registerAction, type AuthFormState } from "@/app/actions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

const initial: AuthFormState = { error: null };

export function AuthForms() {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [loginState, login, loggingIn] = useActionState(loginAction, initial);
  const [registerState, register, registering] = useActionState(registerAction, initial);
  const state = mode === "login" ? loginState : registerState;
  const pending = loggingIn || registering;

  return (
    <div className="flex flex-col gap-4">
      <form action={mode === "login" ? login : register} className="flex flex-col gap-3">
        {mode === "register" && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="organization">Organization</Label>
            <Input id="organization" name="organization" required minLength={2} />
          </div>
        )}
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="email">Email</Label>
          <Input id="email" name="email" type="email" autoComplete="email" required />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            name="password"
            type="password"
            autoComplete={mode === "login" ? "current-password" : "new-password"}
            minLength={mode === "register" ? 8 : 1}
            required
          />
        </div>
        {state.error && <p className="text-sm text-red-400">{state.error}</p>}
        <Button type="submit" disabled={pending}>
          {pending ? "Working…" : mode === "login" ? "Sign in" : "Create workspace"}
        </Button>
      </form>
      <button
        type="button"
        className="text-sm text-muted-foreground underline-offset-4 hover:underline"
        onClick={() => setMode(mode === "login" ? "register" : "login")}
      >
        {mode === "login" ? "New here? Create a workspace" : "Already have an account? Sign in"}
      </button>
    </div>
  );
}
