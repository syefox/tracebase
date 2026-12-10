import "next-auth/jwt";
import NextAuth, { type NextAuthConfig } from "next-auth";
import Credentials from "next-auth/providers/credentials";
import GitHub from "next-auth/providers/github";
import Google from "next-auth/providers/google";
import type { Provider } from "next-auth/providers";

import { apiBaseUrl, type TokenResponse } from "@/lib/api";

declare module "next-auth" {
  interface Session {
    accessToken?: string;
    error?: string;
  }
  interface User {
    accessToken?: string;
    accessTokenExpires?: number;
  }
}

declare module "next-auth/jwt" {
  interface JWT {
    accessToken?: string;
    accessTokenExpires?: number;
  }
}

async function backendLogin(email: string, password: string): Promise<TokenResponse | null> {
  const res = await fetch(`${apiBaseUrl()}/api/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
    cache: "no-store",
  });
  if (!res.ok) return null;
  return (await res.json()) as TokenResponse;
}

async function backendOAuthExchange(email: string, name: string | null | undefined) {
  const secret = process.env.OAUTH_EXCHANGE_SECRET;
  if (!secret) return null;
  const res = await fetch(`${apiBaseUrl()}/api/auth/oauth/exchange`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Exchange-Secret": secret },
    body: JSON.stringify({ email, full_name: name ?? null }),
    cache: "no-store",
  });
  if (!res.ok) return null;
  return (await res.json()) as TokenResponse;
}

const providers: Provider[] = [
  Credentials({
    name: "Email",
    credentials: { email: { label: "Email" }, password: { label: "Password", type: "password" } },
    async authorize(credentials) {
      const email = typeof credentials?.email === "string" ? credentials.email : "";
      const password = typeof credentials?.password === "string" ? credentials.password : "";
      if (!email || !password) return null;
      const token = await backendLogin(email, password);
      if (!token) return null;
      return {
        id: email,
        email,
        accessToken: token.access_token,
        accessTokenExpires: Date.now() + token.expires_in * 1000,
      };
    },
  }),
];

// OAuth providers are enabled only when their credentials are configured.
if (process.env.AUTH_GITHUB_ID && process.env.AUTH_GITHUB_SECRET) providers.push(GitHub);
if (process.env.AUTH_GOOGLE_ID && process.env.AUTH_GOOGLE_SECRET) providers.push(Google);

export const oauthProviders = providers
  .map((p) => (typeof p === "function" ? p() : p))
  .filter((p) => p.id !== "credentials")
  .map((p) => ({ id: p.id, name: p.name }));

export const authConfig = {
  providers,
  session: { strategy: "jwt" },
  pages: { signIn: "/login" },
  trustHost: true,
  callbacks: {
    async jwt({ token, user, account }) {
      if (user?.accessToken) {
        token.accessToken = user.accessToken;
        token.accessTokenExpires = user.accessTokenExpires;
      } else if (account && account.provider !== "credentials" && token.email) {
        const exchanged = await backendOAuthExchange(token.email, token.name);
        if (exchanged) {
          token.accessToken = exchanged.access_token;
          token.accessTokenExpires = Date.now() + exchanged.expires_in * 1000;
        }
      }
      return token;
    },
    async session({ session, token }) {
      const expired = token.accessTokenExpires !== undefined && Date.now() > token.accessTokenExpires;
      session.accessToken = expired ? undefined : token.accessToken;
      if (expired || !token.accessToken) session.error = "BackendTokenMissing";
      return session;
    },
    authorized({ auth, request }) {
      const isDashboard = request.nextUrl.pathname.startsWith("/dashboard");
      return isDashboard ? Boolean(auth?.accessToken) : true;
    },
  },
} satisfies NextAuthConfig;

export const { handlers, auth, signIn, signOut } = NextAuth(authConfig);
