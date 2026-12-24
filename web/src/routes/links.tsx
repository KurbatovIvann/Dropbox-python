import { createFileRoute } from "@tanstack/react-router";

import { linksQuery } from "@/features/sharing/queries";
import { SharedLinksPage } from "@/features/sharing/SharedLinksPage";

export const Route = createFileRoute("/links")({
  // Not awaited: the page opens at once and shows its own skeleton. On hover it starts early.
  loader: ({ context }) => {
    context.queryClient.query(linksQuery).catch(() => undefined);
  },
  component: SharedLinksPage,
});
