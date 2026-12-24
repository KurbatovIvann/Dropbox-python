import type { QueryClient, QueryExecuteOptions, QueryKey } from "@tanstack/react-query";

/**
 * For the loader of a page. Nobody waits for the answer: the page opens at once and shows its own
 * skeleton and its own errors. On hover over a link this starts early.
 */
export function startLoading<Data, Key extends QueryKey>(
  queryClient: QueryClient,
  query: QueryExecuteOptions<Data, Error, Data, Data, Key>,
): void {
  queryClient.query(query).catch(() => undefined);
}
