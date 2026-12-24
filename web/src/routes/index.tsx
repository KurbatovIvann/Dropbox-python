import { createFileRoute } from "@tanstack/react-router";

import { FilesPage } from "@/features/files/FilesPage";
import { useShare } from "@/features/sharing/use-share";
import { UploadButton, UploadHere } from "@/features/upload/UploadButton";
import { useViewer } from "@/features/viewer/use-viewer";

export const Route = createFileRoute("/")({
  component: Files,
});

function Files() {
  const { open, viewer } = useViewer();
  const { share, shareDialog } = useShare();
  return (
    <>
      <FilesPage
        onOpen={open}
        onShare={share}
        upload={<UploadButton />}
        uploadHere={<UploadHere />}
      />
      {viewer}
      {shareDialog}
    </>
  );
}
