import { createFileRoute } from "@tanstack/react-router";

import { RecentPage } from "@/features/files/RecentPage";

export const Route = createFileRoute("/recent")({
  component: RecentPage,
});
