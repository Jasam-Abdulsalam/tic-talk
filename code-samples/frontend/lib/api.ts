// Typed client for the Django API.
//
// All requests go to the same origin (`/api/...`); Next.js proxies them to Django
// (see next.config.ts). Same origin means the session cookie "just works" and CSRF
// protection stays on: we read the `csrftoken` cookie and echo it in a header.
//
// Flutter analogy: this is your `ApiService` class wrapping `http`/`dio`.

import type {
  ChatMessage,
  Conversation,
  ConversationSummary,
  Correction,
  FeedbackItem,
  IdiomSearch,
  SpeakingAttempt,
  SpeakingAttemptSummary,
  Stats,
  Topic,
  User,
} from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public fields?: Record<string, string[]>,
  ) {
    super(message);
  }

  /** First error message for a form field, if any. */
  field(name: string): string | undefined {
    return this.fields?.[name]?.[0];
  }
}

function getCookie(name: string): string | undefined {
  if (typeof document === "undefined") return undefined;
  return document.cookie
    .split("; ")
    .find((row) => row.startsWith(`${name}=`))
    ?.split("=")[1];
}

let csrfReady: Promise<void> | null = null;

/** Make sure the CSRF cookie exists before the first write request. */
async function ensureCsrf(): Promise<string> {
  if (!getCookie("csrftoken")) {
    csrfReady ??= fetch("/api/csrf/", { credentials: "same-origin" }).then(() => undefined);
    await csrfReady;
    csrfReady = null;
  }
  return getCookie("csrftoken") ?? "";
}

async function toApiError(res: Response): Promise<ApiError> {
  try {
    const body = await res.json();
    const err = body?.error;
    if (err) return new ApiError(res.status, err.code, err.message, err.fields);
  } catch {
    /* not JSON */
  }
  const fallback =
    res.status >= 500
      ? "Server error. Please try again."
      : res.status === 429
        ? "Too many requests. Please slow down."
        : "Request failed.";
  return new ApiError(res.status, "error", fallback);
}

type Body = Record<string, unknown> | FormData | undefined;

async function request<T>(method: string, path: string, body?: Body): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (method !== "GET") headers["X-CSRFToken"] = await ensureCsrf();
  const isForm = body instanceof FormData;
  if (body && !isForm) headers["Content-Type"] = "application/json";

  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers,
      credentials: "same-origin",
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
    });
  } catch {
    throw new ApiError(0, "network", "Can't reach the server. Check your connection.");
  }
  if (!res.ok) throw await toApiError(res);
  if (res.status === 204) return undefined as T;
  const type = res.headers.get("content-type") ?? "";
  return (type.includes("application/json") ? res.json() : res.blob()) as Promise<T>;
}

const get = <T>(p: string) => request<T>("GET", p);
const post = <T>(p: string, b?: Body) => request<T>("POST", p, b);
const patch = <T>(p: string, b?: Body) => request<T>("PATCH", p, b);
const del = <T>(p: string) => request<T>("DELETE", p);

// ---------------------------------------------------------------- endpoints

export const api = {
  auth: {
    me: () => get<User>("/auth/me/"),
    login: (email: string, password: string) => post<User>("/auth/login/", { email, password }),
    register: (data: { name: string; email: string; phone: string; password: string }) =>
      post<User>("/auth/register/", data),
    logout: () => post<void>("/auth/logout/"),
    update: (data: Partial<Pick<User, "name" | "phone" | "level">>) =>
      patch<User>("/auth/me/", data),
    changePassword: (current_password: string, new_password: string) =>
      post<void>("/auth/me/password/", { current_password, new_password }),
    uploadAvatar: (file: File) => {
      const form = new FormData();
      form.append("avatar", file);
      return post<User>("/auth/me/avatar/", form);
    },
    removeAvatar: () => del<User>("/auth/me/avatar/"),
  },
  topics: () => get<Topic[]>("/topics/"),
  hints: (topic: string, conversationId: string | null) =>
    post<{ suggestions: { text: string; note: string }[] }>("/hints/", {
      topic,
      conversation_id: conversationId,
    }),
  conversations: {
    list: (topic?: string) =>
      get<ConversationSummary[]>(`/conversations/${topic ? `?topic=${topic}` : ""}`),
    get: (id: string) => get<Conversation>(`/conversations/${id}/`),
    create: (topic: string) => post<Conversation>("/conversations/", { topic }),
    remove: (id: string) => del<void>(`/conversations/${id}/`),
  },
  idioms: {
    list: () => get<IdiomSearch[]>("/idioms/"),
    generate: (sentence: string) => post<IdiomSearch>("/idioms/", { sentence }),
    remove: (id: number) => del<void>(`/idioms/${id}/`),
  },
  speaking: {
    prompt: (exclude?: string) =>
      get<{ prompt: string }>(
        `/speaking/prompt/${exclude ? `?exclude=${encodeURIComponent(exclude)}` : ""}`,
      ),
    analyze: (data: { prompt: string; transcript: string; duration_seconds: number | null }) =>
      post<SpeakingAttempt>("/speaking/attempts/", data),
    list: () => get<SpeakingAttemptSummary[]>("/speaking/attempts/"),
    get: (id: number) => get<SpeakingAttempt>(`/speaking/attempts/${id}/`),
  },
  feedback: {
    list: () => get<FeedbackItem[]>("/feedback/"),
    create: (rating: number, comment: string) =>
      post<FeedbackItem>("/feedback/", { rating, comment }),
  },
  stats: () => get<Stats>("/stats/"),
  transcribe: (audio: Blob) => {
    const form = new FormData();
    const ext = audio.type.includes("mp4") ? "mp4" : audio.type.includes("ogg") ? "ogg" : "webm";
    form.append("audio", audio, `speech.${ext}`);
    return post<{ text: string; duration: number | null }>("/transcribe/", form);
  },
  speak: (text: string) => post<Blob>("/speak/", { text }),
};

// ---------------------------------------------------------------- chat streaming (SSE)

export interface StreamHandlers {
  onUserMessage?: (id: number) => void;
  onDelta: (text: string) => void;
  onCorrection: (messageId: number, correction: Correction) => void;
  onDone: (message: ChatMessage) => void;
}

/**
 * Send a chat message and consume the Server-Sent Events stream.
 * Uses fetch + ReadableStream (EventSource can't POST).
 * Flutter analogy: like listening to a `Stream<String>` from `http.Client.send()`.
 */
export async function streamMessage(
  conversationId: string,
  text: string,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const res = await fetch(`/api/conversations/${conversationId}/messages/`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      "X-CSRFToken": await ensureCsrf(),
    },
    credentials: "same-origin",
    body: JSON.stringify({ text }),
    signal,
  }).catch(() => {
    throw new ApiError(0, "network", "Can't reach the server. Check your connection.");
  });
  if (!res.ok || !res.body) throw await toApiError(res);

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let boundary: number;
    while ((boundary = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data) continue;
      const payload = JSON.parse(data);
      switch (event) {
        case "user_message":
          handlers.onUserMessage?.(payload.id);
          break;
        case "delta":
          handlers.onDelta(payload.text);
          break;
        case "correction": {
          const { message_id, ...correction } = payload;
          handlers.onCorrection(message_id, correction as Correction);
          break;
        }
        case "done":
          handlers.onDone({
            id: payload.id,
            role: "assistant",
            content: payload.content,
            correction: null,
          });
          break;
        case "error":
          throw new ApiError(503, payload.code, payload.message);
      }
    }
  }
}
