/**
 * Strictly typed client for the Tracebase FastAPI backend.
 * Every authenticated call injects the backend JWT as a Bearer header; the
 * backend derives the tenant from that token only.
 */

export type Health = { status: string; database: string };

export type TokenResponse = { access_token: string; token_type: "bearer"; expires_in: number };

export type Me = {
  user: { id: string; email: string; full_name: string | null; role: string; created_at: string };
  tenant: { id: string; name: string };
};

export type DocumentItem = {
  id: string;
  title: string;
  filename: string;
  mime_type: string;
  file_hash: string;
  size_bytes: number;
  page_count: number;
  chunk_count: number;
  status: string;
  created_at: string;
};

export type UploadResponse = { document: DocumentItem; duplicate: boolean };

export type PageChunk = {
  id: string;
  chunk_index: number;
  section: string | null;
  content: string;
};

export type DocumentPage = {
  document_id: string;
  title: string;
  page: number;
  page_count: number;
  chunks: PageChunk[];
};

export type Citation = {
  ref: string;
  document_id: string;
  title: string;
  page: number;
  chunk_id: string;
  score: number;
  snippet: string;
};

export type RouteInfo = { provider: string; model: string; tier: "compact" | "frontier" };

export type ChatResult = {
  answer: string;
  abstained: boolean;
  citations: Citation[];
  route: RouteInfo;
  top_score: number;
  latency_ms: number;
};

export type ChatStreamEvent =
  | { event: "meta"; data: { route: RouteInfo; abstained: boolean; top_score: number } }
  | { event: "citations"; data: Citation[] }
  | { event: "token"; data: { text: string } }
  | { event: "done"; data: ChatResult }
  | { event: "error"; data: { detail: string } };

export type RunStatus = "running" | "pending_approval" | "approving" | "approved" | "rejected" | "failed";

export type ExtractedField = {
  name: string;
  value: string;
  page: number;
  quote: string;
  verified?: boolean;
};

export type ExtractionPayload = {
  document_type: string;
  title: string;
  summary: string;
  fields: ExtractedField[];
};

export type Verification = {
  passed: boolean;
  grounded_ratio: number;
  issues: string[];
};

export type WorkflowRun = {
  id: string;
  document_id: string;
  document_title: string | null;
  status: RunStatus;
  source: "api" | "mcp";
  instruction: string;
  route: string | null;
  proposed_result: ExtractionPayload | null;
  verification: Verification | null;
  final_result: ExtractionPayload | null;
  error: string | null;
  created_at: string;
  decided_at: string | null;
  decision_note: string | null;
};

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

export function apiBaseUrl(): string {
  if (typeof window === "undefined") {
    return process.env.INTERNAL_API_URL ?? process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
  }
  return process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";
}

function authHeaders(token: string | undefined): Record<string, string> {
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function parseError(res: Response): Promise<ApiError> {
  let detail = `HTTP ${res.status}`;
  try {
    const body = (await res.json()) as { detail?: unknown; error?: unknown };
    if (typeof body.detail === "string") detail = body.detail;
    else if (typeof body.error === "string") detail = body.error;
    else if (Array.isArray(body.detail)) detail = "Validation error";
  } catch {
    /* non-JSON body */
  }
  return new ApiError(res.status, detail);
}

export async function request<T>(
  path: string,
  init: RequestInit & { token?: string } = {},
): Promise<T> {
  const { token, headers, ...rest } = init;
  const res = await fetch(`${apiBaseUrl()}${path}`, {
    ...rest,
    headers: {
      ...(rest.body && !(rest.body instanceof FormData) ? { "Content-Type": "application/json" } : {}),
      ...authHeaders(token),
      ...(headers as Record<string, string> | undefined),
    },
    cache: "no-store",
  });
  if (!res.ok) throw await parseError(res);
  return (await res.json()) as T;
}

export const api = {
  health: () => request<Health>("/health"),
  login: (email: string, password: string) =>
    request<TokenResponse>("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  register: (email: string, password: string, organization: string) =>
    request<TokenResponse>("/api/auth/register", {
      method: "POST",
      body: JSON.stringify({ email, password, organization }),
    }),
  me: (token: string) => request<Me>("/api/auth/me", { token }),
  listDocuments: (token: string) => request<DocumentItem[]>("/api/documents", { token }),
  uploadDocument: (token: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<UploadResponse>("/api/documents/upload", { method: "POST", body: form, token });
  },
  deleteDocument: (token: string, id: string) =>
    request<{ deleted: boolean }>(`/api/documents/${id}`, { method: "DELETE", token }),
  getPage: (token: string, documentId: string, page: number) =>
    request<DocumentPage>(`/api/documents/${documentId}/pages/${page}`, { token }),
  chat: (token: string, question: string) =>
    request<ChatResult>("/api/chat", { method: "POST", body: JSON.stringify({ question }), token }),
  listRuns: (token: string, status?: RunStatus) =>
    request<WorkflowRun[]>(`/api/workflows${status ? `?status=${status}` : ""}`, { token }),
  createRun: (token: string, documentId: string, instruction: string) =>
    request<WorkflowRun>("/api/workflows", {
      method: "POST",
      body: JSON.stringify({ document_id: documentId, instruction }),
      token,
    }),
  approveRun: (token: string, runId: string, note?: string) =>
    request<WorkflowRun>(`/api/workflows/${runId}/approve`, {
      method: "POST",
      body: JSON.stringify({ note: note ?? null }),
      token,
    }),
  rejectRun: (token: string, runId: string, note?: string) =>
    request<WorkflowRun>(`/api/workflows/${runId}/reject`, {
      method: "POST",
      body: JSON.stringify({ note: note ?? null }),
      token,
    }),
};

/** Incrementally parse a text/event-stream buffer. Returns parsed events + unconsumed tail. */
export function parseSseBuffer(buffer: string): { events: ChatStreamEvent[]; rest: string } {
  const normalized = buffer.replace(/\r\n/g, "\n");
  const blocks = normalized.split("\n\n");
  const rest = blocks.pop() ?? "";
  const events: ChatStreamEvent[] = [];
  for (const block of blocks) {
    let name = "message";
    const dataLines: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) name = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
    }
    if (dataLines.length === 0) continue;
    try {
      const data: unknown = JSON.parse(dataLines.join("\n"));
      events.push({ event: name, data } as ChatStreamEvent);
    } catch {
      /* ignore malformed frame */
    }
  }
  return { events, rest };
}

/** POST /api/chat/stream and yield typed SSE events. */
export async function* streamChat(
  token: string,
  question: string,
  signal?: AbortSignal,
): AsyncGenerator<ChatStreamEvent> {
  const res = await fetch(`${apiBaseUrl()}/api/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream", ...authHeaders(token) },
    body: JSON.stringify({ question }),
    signal,
  });
  if (!res.ok || !res.body) throw await parseError(res);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const { events, rest } = parseSseBuffer(buffer);
    buffer = rest;
    for (const evt of events) yield evt;
  }
  const { events } = parseSseBuffer(`${buffer}\n\n`);
  for (const evt of events) yield evt;
}
