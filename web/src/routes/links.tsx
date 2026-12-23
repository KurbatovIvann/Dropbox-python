import { createFileRoute } from "@tanstack/react-router";

import { SharedLinksPage } from "@/features/sharing/SharedLinksPage";

export const Route = createFileRoute("/links")({
  component: SharedLinksPage,
});
