import { createFileRoute } from "@tanstack/react-router";

import { trashQuery } from "@/features/trash/queries";
import { TrashPage } from "@/features/trash/TrashPage";

import { startLoading } from "./-start-loading";

export const Route = createFileRoute("/trash")({
  loader: ({ context }) => {
    startLoading(context.queryClient, trashQuery);
  },
  component: TrashPage,
});
