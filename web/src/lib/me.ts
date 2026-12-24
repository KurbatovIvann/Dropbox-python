import { queryOptions, type QueryClient } from "@tanstack/react-query";

import { apiJson, type Schemas } from "./api";

/** `used_bytes` counts ready files, those in trash too; `reserved_bytes` unfinished uploads. */
export type Me = Schemas["Me"];

/** The account and how much of its space is taken. */
export const meQuery = queryOptions({
  queryKey: ["me"],
  queryFn: () => apiJson<Me>("/me"),
});

/** After something that takes or frees space. */
export const refreshSpace = (queryClient: QueryClient) =>
  queryClient.invalidateQueries({ queryKey: meQuery.queryKey });
