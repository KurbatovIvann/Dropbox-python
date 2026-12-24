import { createFileRoute } from "@tanstack/react-router";

import { folderQuery } from "@/features/files/queries";
import { FilesPage } from "@/features/files/FilesPage";
import { useShare } from "@/features/sharing/use-share";
import { UploadButton, UploadHere } from "@/features/upload/UploadButton";
import { useViewer } from "@/features/viewer/use-viewer";

export const Route = createFileRoute("/")({
  // Not awaited: the page opens at once and shows its own skeleton. On hover it starts early.
  loader: ({ context }) => {
    context.queryClient.query(folderQuery(null)).catch(() => undefined);
  },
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
