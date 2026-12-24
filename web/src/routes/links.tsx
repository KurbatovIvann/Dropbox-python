import { createFileRoute } from "@tanstack/react-router";

import { linksQuery } from "@/features/sharing/queries";
import { SharedLinksPage } from "@/features/sharing/SharedLinksPage";

import { startLoading } from "./-start-loading";

export const Route = createFileRoute("/links")({
  loader: ({ context }) => {
    startLoading(context.queryClient, linksQuery);
  },
  component: SharedLinksPage,
});
