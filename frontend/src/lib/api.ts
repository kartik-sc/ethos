import { reloadAt } from "@/lib/auth";

const API_BASE = "/api/v1";
const CSRF_HEADER = "X-CSRF-Token";

let csrfToken: string | null = null;
let signedOutHandler: () => void = redirectToLogin;

/** Remembers the session's CSRF token; the Session query keeps it fresh. */
export function setCsrfToken(token: string | null): void {
  csrfToken = token;
}

/** Lets the app (and tests) replace the default full-page redirect to the login screen. */
export function setSignedOutHandler(handler: (() => void) | null): void {
  signedOutHandler = handler ?? redirectToLogin;
}

function redirectToLogin(): void {
  if (window.location.pathname !== "/login") reloadAt("/login");
}

async function loadCsrfToken(): Promise<string | null> {
  if (csrfToken) return csrfToken;
  try {
    const response = await fetch(`${API_BASE}/auth/session`, {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
    const body = (await response.json()) as { csrf_token?: string | null };
    csrfToken = body.csrf_token ?? null;
  } catch {
    csrfToken = null;
  }
  return csrfToken;
}

const isWrite = (method: string) => !["GET", "HEAD", "OPTIONS"].includes(method);

async function isCsrfRejection(response: Response): Promise<boolean> {
  if (response.status !== 403) return false;
  const body = (await response
    .clone()
    .json()
    .catch(() => null)) as { detail?: unknown } | null;
  return body?.detail === "CSRF check failed";
}

/**
 * Every API call goes through here: it adds the CSRF token to writes, retries once when the
 * token was stale, and sends the browser to the login screen when the session has ended.
 */
async function send(path: string, init: RequestInit, attempt = 0): Promise<Response> {
  const method = init.method ?? "GET";
  const headers = new Headers(init.headers);
  if (isWrite(method)) {
    const token = await loadCsrfToken();
    if (token) headers.set(CSRF_HEADER, token);
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
      credentials: "same-origin",
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError("API unreachable", null);
  }

  if (response.status === 401 && !path.startsWith("/auth/")) signedOutHandler();
  if (attempt === 0 && isWrite(method) && (await isCsrfRejection(response))) {
    csrfToken = null;
    return send(path, init, attempt + 1);
  }
  return response;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number | null,
    /** The parsed JSON error body, for responses that carry more than a message. */
    readonly body: unknown = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

interface RequestOptions {
  signal?: AbortSignal;
  /** Non-2xx statuses whose JSON body is still a valid typed response. */
  acceptStatuses?: readonly number[];
}

function request(
  method: string,
  path: string,
  init: { body?: unknown; signal?: AbortSignal; keepalive?: boolean },
): Promise<Response> {
  return send(path, {
    method,
    signal: init.signal,
    headers: {
      Accept: "application/json",
      ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
    keepalive: init.keepalive,
  });
}

async function failure(response: Response): Promise<ApiError> {
  const body: unknown = await response.json().catch(() => null);
  const detail =
    body && typeof body === "object" && "detail" in body && typeof body.detail === "string"
      ? body.detail
      : `Request failed with ${response.status}`;
  return new ApiError(detail, response.status, body);
}

export async function apiGet<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await request("GET", path, { signal: options.signal });
  const accepted = response.ok || options.acceptStatuses?.includes(response.status);
  if (!accepted) throw await failure(response);
  return (await response.json()) as T;
}

export async function apiSend<T = void>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  options: { keepalive?: boolean } = {},
): Promise<T> {
  const response = await request(method, path, { body, keepalive: options.keepalive });
  if (!response.ok) throw await failure(response);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** Sends a file as the raw request body; query parameters carry its name and options. */
export async function apiUpload<T>(path: string, file: Blob, query: URLSearchParams): Promise<T> {
  const response = await send(`${path}?${query}`, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": file.type || "application/octet-stream",
    },
    body: file,
  });
  if (!response.ok) throw await failure(response);
  return (await response.json()) as T;
}
