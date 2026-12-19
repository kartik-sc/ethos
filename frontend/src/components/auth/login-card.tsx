"use client";

import { useSearchParams } from "next/navigation";
import { useEffect } from "react";

import { EthosMark } from "@/components/shell/ethos-mark";
import { Button, buttonVariants } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useDevLogin, useSession } from "@/hooks/use-session";
import { GOOGLE_LOGIN_URL, loginErrorMessage, reloadAt } from "@/lib/auth";
import { cn } from "@/lib/utils";

export function LoginCard() {
  const session = useSession();
  const devLogin = useDevLogin();
  const error = loginErrorMessage(useSearchParams().get("error"));
  const state = session.data;

  useEffect(() => {
    if (state?.authenticated) reloadAt("/");
  }, [state?.authenticated]);

  const nothingConfigured = state && !state.google_enabled && !state.dev_login_enabled;

  return (
    <div className="w-full max-w-sm rounded-2xl border border-border bg-card p-8 shadow-2xl shadow-black/20">
      <div className="flex items-center gap-2.5">
        <EthosMark />
        <span className="font-mono text-sm font-semibold tracking-tight">ethos</span>
      </div>
      <h1 className="mt-8 text-xl font-semibold tracking-tight">Sign in</h1>
      <p className="mt-1 text-sm text-muted-foreground">Ethos is a private workspace.</p>

      {error && (
        <p
          role="alert"
          className="mt-5 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
        >
          {error}
        </p>
      )}

      <div className="mt-6 flex flex-col gap-2">
        {session.isPending && <Skeleton className="h-9 w-full" />}
        {session.isError && (
          <p role="alert" className="text-sm text-destructive">
            Can&apos;t reach Ethos right now.{" "}
            <button type="button" className="underline" onClick={() => void session.refetch()}>
              Retry
            </button>
          </p>
        )}
        {state?.google_enabled && (
          // A full navigation, not fetch: the backend redirects on to Google.
          <a
            href={GOOGLE_LOGIN_URL}
            className={cn(buttonVariants({ size: "lg" }), "w-full justify-center")}
          >
            Continue with Google
          </a>
        )}
        {state?.dev_login_enabled && (
          <>
            <Button
              type="button"
              variant="outline"
              size="lg"
              className="w-full"
              disabled={devLogin.isPending}
              onClick={() => devLogin.mutate()}
            >
              Continue as local owner
            </Button>
            <p className="text-xs text-muted-foreground">
              Development shortcut. It is refused when ENVIRONMENT is not development.
            </p>
          </>
        )}
        {devLogin.isError && (
          <p role="alert" className="text-sm text-destructive">
            {devLogin.error.message}
          </p>
        )}
        {nothingConfigured && (
          <p className="text-sm text-muted-foreground">
            Sign-in isn&apos;t configured. Set the Google credentials described in the README.
          </p>
        )}
      </div>
    </div>
  );
}
