import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { SessionState } from "@/lib/types/auth";

import { LoginCard } from "./login-card";

let search = "";
vi.mock("next/navigation", () => ({ useSearchParams: () => new URLSearchParams(search) }));

const signedOut: SessionState = {
  authenticated: false,
  email: null,
  csrf_token: null,
  google_enabled: true,
  dev_login_enabled: false,
};

function renderWith(state: SessionState) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(new Response(JSON.stringify(state), { status: 200 })),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <LoginCard />
    </QueryClientProvider>,
  );
}

describe("LoginCard", () => {
  beforeEach(() => {
    search = "";
  });

  it("offers Google as a full navigation to the backend", async () => {
    renderWith(signedOut);

    const link = await screen.findByRole("link", { name: "Continue with Google" });
    expect(link).toHaveAttribute("href", "/api/v1/auth/google/login");
    expect(screen.queryByRole("button", { name: /local owner/i })).not.toBeInTheDocument();
  });

  it("explains why a sign-in was turned away", async () => {
    search = "error=not_authorised";
    renderWith(signedOut);

    expect(await screen.findByRole("alert")).toHaveTextContent("isn't the owner");
  });

  it("shows the development shortcut only when the server offers it", async () => {
    renderWith({ ...signedOut, google_enabled: false, dev_login_enabled: true });

    expect(await screen.findByRole("button", { name: "Continue as local owner" })).toBeVisible();
    expect(screen.queryByRole("link", { name: /google/i })).not.toBeInTheDocument();
  });

  it("says so plainly when nothing is configured", async () => {
    renderWith({ ...signedOut, google_enabled: false });

    expect(await screen.findByText(/Sign-in isn't configured/)).toBeVisible();
  });
});
