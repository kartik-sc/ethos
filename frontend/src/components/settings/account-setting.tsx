"use client";

import { Skeleton } from "@/components/ui/skeleton";
import { Button } from "@/components/ui/button";
import { useSession, useSignOut, useSignOutEverywhere } from "@/hooks/use-session";

export function AccountSetting() {
  const { data } = useSession();
  const signOut = useSignOut();
  const signOutEverywhere = useSignOutEverywhere();
  const busy = signOut.isPending || signOutEverywhere.isPending;

  return (
    <div className="flex flex-col items-start gap-2 sm:items-end">
      {data ? (
        <p className="font-mono text-xs text-muted-foreground">{data.email}</p>
      ) : (
        <Skeleton className="h-4 w-40" />
      )}
      <div className="flex gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() => signOut.mutate()}
        >
          Sign out
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={busy}
          onClick={() => signOutEverywhere.mutate()}
        >
          Sign out everywhere
        </Button>
      </div>
      {(signOut.isError || signOutEverywhere.isError) && (
        <p role="alert" className="text-xs text-destructive">
          Couldn&apos;t sign out. Try again.
        </p>
      )}
    </div>
  );
}
