import { queryOptions, type QueryClient } from "@tanstack/react-query";

import { apiJson } from "./api";

export interface Me {
  id: string;
  email: string;
  email_verified: boolean;
  quota_bytes: number;
  /** Ready files, those in trash too. */
  used_bytes: number;
  /** Unfinished uploads. */
  reserved_bytes: number;
}

/** The account and how much of its space is taken. */
export const meQuery = queryOptions({
  queryKey: ["me"],
  queryFn: () => apiJson<Me>("/me"),
});

/** After something that takes or frees space. */
export const refreshSpace = (queryClient: QueryClient) =>
  queryClient.invalidateQueries({ queryKey: meQuery.queryKey });
