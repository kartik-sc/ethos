"use client";

import { useEffect } from "react";

import { useSession } from "@/hooks/use-session";
import { reloadAt } from "@/lib/auth";

/** Primes the CSRF token and sends a signed-out browser to the login screen. */
export function SessionGuard() {
  const { data } = useSession();
  const signedOut = data !== undefined && !data.authenticated;

  useEffect(() => {
    if (signedOut) reloadAt("/login");
  }, [signedOut]);

  return null;
}
