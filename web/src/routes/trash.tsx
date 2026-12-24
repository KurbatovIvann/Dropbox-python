import { createFileRoute } from "@tanstack/react-router";

import { trashQuery } from "@/features/trash/queries";
import { TrashPage } from "@/features/trash/TrashPage";

export const Route = createFileRoute("/trash")({
  // Not awaited: the page opens at once and shows its own skeleton. On hover it starts early.
  loader: ({ context }) => {
    context.queryClient.query(trashQuery).catch(() => undefined);
  },
  component: TrashPage,
});
