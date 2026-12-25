import { useNavigate, useRouter } from "@tanstack/react-router";
import { useCallback } from "react";

/** Leaves the search for the page where it began, or for Files when it was opened from its address. */
export function useClearSearch() {
  const navigate = useNavigate();
  const { history } = useRouter();
  return useCallback(() => {
    // The results stay on the screen while the next page loads: a second click must not go further.
    if (history.location.pathname !== "/search") return;
    if (history.canGoBack()) history.back();
    else void navigate({ to: "/" });
  }, [navigate, history]);
}
