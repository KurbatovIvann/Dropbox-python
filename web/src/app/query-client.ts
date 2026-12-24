import { QueryClient } from "@tanstack/react-query";

import { ApiError } from "@/lib/api";

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      // Without a network a press fails at once. By default it would wait for one, silently.
      mutations: { networkMode: "always" },
      queries: {
        staleTime: 30_000,
        // Asking again does not change a 4xx answer.
        retry: (failures, error) =>
          failures < 1 && !(error instanceof ApiError && error.status < 500),
      },
    },
  });
}
