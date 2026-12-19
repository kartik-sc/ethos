export const GOOGLE_LOGIN_URL = "/api/v1/auth/google/login";

/**
 * A full page load, not client routing: when the session starts or ends, nothing signed-in may
 * survive in the query cache, stores or the router's prefetched pages.
 */
export function reloadAt(path: "/" | "/login"): void {
  window.location.assign(path);
}

const LOGIN_ERRORS: Record<string, string> = {
  not_authorised: "That Google account isn't the owner of this Ethos.",
  google_denied: "Google sign-in was cancelled.",
  invalid_state: "That sign-in attempt expired. Please try again.",
  google_not_configured: "Google sign-in isn't set up on this server yet.",
  google_unreachable: "Couldn't reach Google. Try again in a moment.",
  code_rejected: "Google didn't confirm the sign-in. Please try again.",
  invalid_token: "Google didn't confirm the sign-in. Please try again.",
};

/** Maps the `?error=` code the backend puts on /login to words; unknown codes stay generic. */
export function loginErrorMessage(code: string | null): string | null {
  if (!code) return null;
  return LOGIN_ERRORS[code] ?? "Sign-in failed. Please try again.";
}
