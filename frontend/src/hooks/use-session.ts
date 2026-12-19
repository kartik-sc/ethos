import { useMutation, useQueryClient } from "@tanstack/react-query";

import { reloadAt } from "@/lib/auth";
import { apiGet, apiSend, setCsrfToken } from "@/lib/api";
import { useQuery } from "@/lib/query";
import type { SessionState } from "@/lib/types/auth";

const sessionKey = ["session"] as const;

function adopt(state: SessionState): SessionState {
  setCsrfToken(state.csrf_token);
  return state;
}

export function useSession() {
  return useQuery({
    queryKey: sessionKey,
    queryFn: async ({ signal }) => adopt(await apiGet<SessionState>("/auth/session", { signal })),
    staleTime: 5 * 60_000,
    retry: false,
  });
}

/** A full page load afterwards, so no signed-in data survives in client caches or stores. */
function useEndSession(path: "/auth/logout" | "/auth/logout-all") {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiSend("POST", path),
    onSuccess: () => {
      setCsrfToken(null);
      queryClient.clear();
      reloadAt("/login");
    },
  });
}

export const useSignOut = () => useEndSession("/auth/logout");
export const useSignOutEverywhere = () => useEndSession("/auth/logout-all");

export function useDevLogin() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => apiSend<SessionState>("POST", "/auth/dev-login"),
    onSuccess: (state) => {
      queryClient.setQueryData(sessionKey, adopt(state));
      reloadAt("/");
    },
  });
}
