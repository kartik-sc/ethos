// @vitest-environment node
import { NextRequest } from "next/server";
import { describe, expect, it } from "vitest";

import { proxy } from "./proxy";

function visit(path: string, headers: Record<string, string> = {}) {
  return proxy(new NextRequest(`http://0.0.0.0:3000${path}`, { headers }));
}

describe("proxy", () => {
  it("lets a request with a session cookie through", () => {
    const response = visit("/tasks", { cookie: "ethos_session=abc" });
    expect(response.headers.get("x-middleware-next")).toBe("1");
  });

  it("accepts the __Host- cookie used over https", () => {
    const response = visit("/tasks", { cookie: "__Host-ethos_session=abc" });
    expect(response.headers.get("x-middleware-next")).toBe("1");
  });

  it("sends a signed-out visitor to /login on the address they used", () => {
    const response = visit("/tasks", {
      host: "ethos.example.com",
      "x-forwarded-proto": "https",
    });
    expect(response.status).toBe(307);
    expect(response.headers.get("location")).toBe("https://ethos.example.com/login");
  });

  it("prefers the forwarded host over the internal one", () => {
    const response = visit("/", { host: "web:3000", "x-forwarded-host": "localhost:8080" });
    expect(response.headers.get("location")).toBe("http://localhost:8080/login");
  });

  it("falls back to the request's own address, as the container healthcheck sees it", () => {
    const response = visit("/", { host: "127.0.0.1:3000" });
    expect(response.headers.get("location")).toBe("http://127.0.0.1:3000/login");
  });
});
