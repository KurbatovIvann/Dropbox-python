import type { QueryClient } from "@tanstack/react-query";
import {
  createRootRouteWithContext,
  Outlet,
  redirect,
  useLocation,
  useNavigate,
} from "@tanstack/react-router";
import { useEffect } from "react";

import { AppHeader } from "@/features/auth/AppHeader";
import { ensureSession, signOut, useAuthState } from "@/lib/auth";

export interface RouterContext {
  queryClient: QueryClient;
}

/** Pages for signed-out visitors; every other page needs a session. */
const PUBLIC_PATHS = new Set(["/sign-in", "/sign-up"]);

export const Route = createRootRouteWithContext<RouterContext>()({
  beforeLoad: async ({ location }) => {
    const user = await ensureSession();
    const isPublic = PUBLIC_PATHS.has(location.pathname);
    if (!user && !isPublic) redirect({ to: "/sign-in", throw: true });
    if (user && isPublic) redirect({ to: "/", throw: true });
  },
  component: RootLayout,
});

function RootLayout() {
  const auth = useAuthState();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const isPublic = PUBLIC_PATHS.has(pathname);

  // Sign-out (button, or a second 401 from the API) sends the user back to the sign-in page.
  useEffect(() => {
    if (auth.status === "signed-out" && !isPublic) void navigate({ to: "/sign-in" });
  }, [auth.status, isPublic, navigate]);

  return (
    <div className="min-h-dvh">
      {auth.status === "signed-in" && !isPublic && (
        <AppHeader email={auth.user.email} onSignOut={() => void signOut()} />
      )}
      <Outlet />
    </div>
  );
}
