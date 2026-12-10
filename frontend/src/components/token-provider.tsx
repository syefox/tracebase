"use client";

import { createContext, useContext, type ReactNode } from "react";

const TokenContext = createContext<string | null>(null);

export function TokenProvider({ token, children }: { token: string; children: ReactNode }) {
  return <TokenContext.Provider value={token}>{children}</TokenContext.Provider>;
}

/** Backend JWT for the signed-in user (only available inside the dashboard shell). */
export function useAccessToken(): string {
  const token = useContext(TokenContext);
  if (!token) throw new Error("useAccessToken must be used inside <TokenProvider>");
  return token;
}
