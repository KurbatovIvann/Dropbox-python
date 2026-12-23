import { createFileRoute } from "@tanstack/react-router";

import { RecentPage } from "@/features/files/RecentPage";
import { useShare } from "@/features/sharing/use-share";

export const Route = createFileRoute("/recent")({
  component: Recent,
});

function Recent() {
  const { share, shareDialog } = useShare();
  return (
    <>
      <RecentPage onShare={share} />
      {shareDialog}
    </>
  );
}
