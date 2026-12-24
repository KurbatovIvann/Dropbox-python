import { createFileRoute } from "@tanstack/react-router";

import { filesQuery } from "@/features/files/queries";
import { RecentPage } from "@/features/files/RecentPage";
import { useShare } from "@/features/sharing/use-share";
import { UploadHere } from "@/features/upload/UploadButton";
import { useViewer } from "@/features/viewer/use-viewer";

export const Route = createFileRoute("/recent")({
  // Not awaited: the page opens at once and shows its own skeleton. On hover it starts early.
  loader: ({ context }) => {
    context.queryClient.query(filesQuery).catch(() => undefined);
  },
  component: Recent,
});

function Recent() {
  const { open, viewer } = useViewer();
  const { share, shareDialog } = useShare();
  return (
    <>
      <RecentPage onOpen={open} onShare={share} uploadHere={<UploadHere />} />
      {viewer}
      {shareDialog}
    </>
  );
}
