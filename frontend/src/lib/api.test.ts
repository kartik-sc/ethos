import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiGet, apiSend, apiUpload, setCsrfToken, setSignedOutHandler } from "./api";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const sessionWith = (token: string) => json({ authenticated: true, csrf_token: token });

function callsTo(fetchMock: ReturnType<typeof vi.fn>, path: string) {
  return fetchMock.mock.calls.filter(([url]) => url === `/api/v1${path}`);
}

function csrfOf(call: unknown[]): string | null {
  return new Headers((call[1] as RequestInit).headers).get("X-CSRF-Token");
}

describe("api client sessions", () => {
  const fetchMock = vi.fn();
  const signedOut = vi.fn();

  beforeEach(() => {
    fetchMock.mockReset();
    signedOut.mockReset();
    vi.stubGlobal("fetch", fetchMock);
    setCsrfToken(null);
    setSignedOutHandler(signedOut);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    setSignedOutHandler(null);
  });

  it("reads without a CSRF token and without asking for one", async () => {
    fetchMock.mockResolvedValueOnce(json([]));

    await apiGet("/tasks");

    expect(csrfOf(fetchMock.mock.calls[0])).toBeNull();
    expect(callsTo(fetchMock, "/auth/session")).toHaveLength(0);
  });

  it("fetches the CSRF token once and sends it on every write", async () => {
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url.endsWith("/auth/session") ? sessionWith("tok-1") : json({ ok: true })),
    );

    await apiSend("POST", "/tasks", { title: "a" });
    await apiSend("PATCH", "/tasks/1", { title: "b" });

    expect(callsTo(fetchMock, "/auth/session")).toHaveLength(1);
    expect(csrfOf(callsTo(fetchMock, "/tasks")[0])).toBe("tok-1");
    expect(csrfOf(callsTo(fetchMock, "/tasks/1")[0])).toBe("tok-1");
  });

  it("uses a token handed over by the session query without another request", async () => {
    setCsrfToken("from-query");
    fetchMock.mockResolvedValueOnce(json({}));

    await apiSend("DELETE", "/tasks/1");

    expect(callsTo(fetchMock, "/auth/session")).toHaveLength(0);
    expect(csrfOf(fetchMock.mock.calls[0])).toBe("from-query");
  });

  it("refreshes a stale token and retries a rejected write exactly once", async () => {
    setCsrfToken("stale");
    fetchMock
      .mockResolvedValueOnce(json({ detail: "CSRF check failed" }, 403))
      .mockResolvedValueOnce(sessionWith("fresh"))
      .mockResolvedValueOnce(json({ id: 1 }, 201));

    await expect(apiSend("POST", "/tasks", { title: "a" })).resolves.toEqual({ id: 1 });

    const writes = callsTo(fetchMock, "/tasks");
    expect(writes.map(csrfOf)).toEqual(["stale", "fresh"]);
  });

  it("gives up after one retry rather than looping", async () => {
    setCsrfToken("stale");
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(
        url.endsWith("/auth/session")
          ? sessionWith("still-wrong")
          : json({ detail: "CSRF check failed" }, 403),
      ),
    );

    await expect(apiSend("POST", "/tasks", {})).rejects.toMatchObject({ status: 403 });
    expect(callsTo(fetchMock, "/tasks")).toHaveLength(2);
  });

  it("does not retry a 403 that is not about CSRF", async () => {
    setCsrfToken("tok");
    fetchMock.mockResolvedValueOnce(json({ detail: "Forbidden" }, 403));

    await expect(apiSend("POST", "/tasks", {})).rejects.toMatchObject({ status: 403 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("sends a signed-out browser to the login screen", async () => {
    fetchMock.mockResolvedValueOnce(json({ detail: "Not signed in" }, 401));

    await expect(apiGet("/tasks")).rejects.toMatchObject({ status: 401 });
    expect(signedOut).toHaveBeenCalledOnce();
  });

  it("does not treat the session probe itself as a sign-out", async () => {
    fetchMock.mockResolvedValueOnce(json({ detail: "Not signed in" }, 401));

    await expect(apiGet("/auth/session")).rejects.toMatchObject({ status: 401 });
    expect(signedOut).not.toHaveBeenCalled();
  });

  it("adds the token to uploads too", async () => {
    setCsrfToken("tok");
    fetchMock.mockResolvedValueOnce(json({ id: "f" }, 201));

    await apiUpload("/files", new Blob(["x"]), new URLSearchParams({ name: "a.txt" }));

    expect(csrfOf(fetchMock.mock.calls[0])).toBe("tok");
  });
});
