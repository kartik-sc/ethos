import { type NextRequest, NextResponse } from "next/server";

const SESSION_COOKIES = ["__Host-ethos_session", "ethos_session"];

/** The address the browser used. Behind Caddy, Next only sees its own internal origin. */
function publicOrigin(request: NextRequest): string {
  const protocol =
    request.headers.get("x-forwarded-proto")?.split(",")[0]?.trim() ??
    request.nextUrl.protocol.replace(":", "");
  const host =
    request.headers.get("x-forwarded-host")?.split(",")[0]?.trim() ??
    request.headers.get("host") ??
    request.nextUrl.host;
  return `${protocol}://${host}`;
}

/**
 * A fast, optimistic gate: no session cookie means no page, so a signed-out visitor never sees
 * the app shell. It cannot tell a valid cookie from a stale one; the API does that on every
 * request and answers 401, which sends the browser to /login.
 */
export function proxy(request: NextRequest) {
  if (SESSION_COOKIES.some((name) => request.cookies.has(name))) return NextResponse.next();
  return NextResponse.redirect(new URL("/login", publicOrigin(request)));
}

export const config = {
  matcher: [
    "/((?!api/|_next/|login|icons/|manifest.webmanifest|icon.svg|apple-icon.png|favicon.ico).*)",
  ],
};
