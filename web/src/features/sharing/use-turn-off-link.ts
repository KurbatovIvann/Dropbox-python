import { useMutation, useQueryClient } from "@tanstack/react-query";

import { linksQuery, turnOffLink, type SharedLink } from "./queries";

/** Turns a link off and takes it out of the list at once. The callbacks run also if the row is gone. */
export function useTurnOffLink(
  link: SharedLink,
  { onSuccess, onError }: { onSuccess?: () => void; onError?: (error: Error) => void } = {},
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => turnOffLink(link.id),
    onSuccess: () => {
      queryClient.setQueryData(linksQuery.queryKey, (all) =>
        all?.filter(({ id }) => id !== link.id),
      );
      void queryClient.invalidateQueries(linksQuery);
      onSuccess?.();
    },
    onError: (error) => onError?.(error),
  });
}
