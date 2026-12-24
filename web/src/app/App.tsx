import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { useEffect, useState } from "react";

import { getAuthState, subscribeAuth } from "@/lib/auth";

import { createQueryClient } from "./query-client";
import { createAppRouter } from "./router";

export function App() {
  const [queryClient] = useState(createQueryClient);
  // What one account has loaded is never for the next one, however the session ended.
  useEffect(
    () =>
      subscribeAuth(() => {
        if (getAuthState().status === "signed-out") queryClient.clear();
      }),
    [queryClient],
  );
  const [router] = useState(() => createAppRouter(queryClient));

  return (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}
