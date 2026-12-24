import { createFileRoute } from "@tanstack/react-router";

import { RecentPage } from "@/features/files/RecentPage";
import { useShare } from "@/features/sharing/use-share";
import { UploadHere } from "@/features/upload/UploadButton";
import { useViewer } from "@/features/viewer/use-viewer";

export const Route = createFileRoute("/recent")({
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
