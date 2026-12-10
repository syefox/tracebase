"use server";

import { AuthError } from "next-auth";

import { api, ApiError } from "@/lib/api";
import { signIn, signOut } from "@/lib/auth";

export type AuthFormState = { error: string | null };

const DEMO_EMAIL = process.env.DEMO_EMAIL ?? "demo@tracebase.dev";
const DEMO_PASSWORD = process.env.DEMO_PASSWORD ?? "tracebase-demo";

async function credentialsSignIn(email: string, password: string): Promise<AuthFormState> {
  try {
    await signIn("credentials", { email, password, redirectTo: "/dashboard" });
  } catch (error) {
    if (error instanceof AuthError) return { error: "Invalid email or password." };
    throw error; // NEXT_REDIRECT must propagate
  }
  return { error: null };
}

export async function loginAction(_prev: AuthFormState, formData: FormData): Promise<AuthFormState> {
  const email = String(formData.get("email") ?? "");
  const password = String(formData.get("password") ?? "");
  return credentialsSignIn(email, password);
}

export async function registerAction(
  _prev: AuthFormState,
  formData: FormData,
): Promise<AuthFormState> {
  const email = String(formData.get("email") ?? "");
  const password = String(formData.get("password") ?? "");
  const organization = String(formData.get("organization") ?? "");
  try {
    await api.register(email, password, organization);
  } catch (error) {
    if (error instanceof ApiError) return { error: error.message };
    return { error: "Registration failed." };
  }
  return credentialsSignIn(email, password);
}

export async function demoLoginAction(): Promise<void> {
  await signIn("credentials", { email: DEMO_EMAIL, password: DEMO_PASSWORD, redirectTo: "/dashboard" });
}

export async function oauthLoginAction(provider: string): Promise<void> {
  await signIn(provider, { redirectTo: "/dashboard" });
}

export async function signOutAction(): Promise<void> {
  await signOut({ redirectTo: "/" });
}
