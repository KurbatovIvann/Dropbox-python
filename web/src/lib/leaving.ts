import { useMutationState } from "@tanstack/react-query";
import { useMemo } from "react";

/**
 * The key of a change that takes an item off the page it is on, with `{ id }` as its variables.
 * The item is hidden from the press until the lists are loaded again, and is back if it fails.
 */
export const LEAVING = ["leaving"] as const;

export interface Leaving {
  id: string;
}

/** The items without those on their way out. */
export function useStaying<T extends { id: string }>(items: T[]): T[] {
  const leaving = useMutationState({
    filters: { mutationKey: LEAVING, status: "pending" },
    select: ({ state }) => (state.variables as Leaving).id,
  });
  return useMemo(() => items.filter(({ id }) => !leaving.includes(id)), [items, leaving]);
}
