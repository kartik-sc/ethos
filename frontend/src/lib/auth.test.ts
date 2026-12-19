import { describe, expect, it } from "vitest";

import { loginErrorMessage } from "./auth";

describe("loginErrorMessage", () => {
  it("is silent when there is no error", () => {
    expect(loginErrorMessage(null)).toBeNull();
    expect(loginErrorMessage("")).toBeNull();
  });

  it("explains the codes the backend sends", () => {
    expect(loginErrorMessage("not_authorised")).toMatch(/isn't the owner/);
    expect(loginErrorMessage("google_denied")).toMatch(/cancelled/);
  });

  it("never echoes an unknown code back into the page", () => {
    const message = loginErrorMessage("<script>alert(1)</script>");
    expect(message).toBe("Sign-in failed. Please try again.");
  });
});
