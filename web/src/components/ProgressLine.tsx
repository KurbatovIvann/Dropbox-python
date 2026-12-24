import { useIsFetching } from "@tanstack/react-query";
import { useRouterState } from "@tanstack/react-router";

import { isNotPreview } from "@/lib/file-links";

/**
 * A thin line at the top of the window: the next page is on its way, or what is on the screen is
 * being asked for again. What loads for the first time has a skeleton in its place instead.
 */
export function ProgressLine() {
  const isMoving = useRouterState({ select: ({ isLoading }) => isLoading });
  const refreshing = useIsFetching({
    predicate: (query) => query.state.data !== undefined && isNotPreview(query),
  });
  if (!isMoving && refreshing === 0) return null;
  return (
    <div
      aria-hidden="true"
      data-testid="progress-line"
      className="pointer-events-none fixed inset-x-0 top-0 z-40 h-[3px] animate-appear overflow-hidden bg-primary/25"
    >
      <div className="h-full w-1/4 animate-travel rounded-full bg-primary motion-reduce:w-full motion-reduce:animate-pulse" />
    </div>
  );
}
