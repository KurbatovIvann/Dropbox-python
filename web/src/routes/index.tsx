import { createFileRoute } from "@tanstack/react-router";

import { FilesPage } from "@/features/files/FilesPage";
import { useShare } from "@/features/sharing/use-share";
import { useViewer } from "@/features/viewer/use-viewer";

export const Route = createFileRoute("/")({
  component: Files,
});

function Files() {
  const { open, viewer } = useViewer();
  const { share, shareDialog } = useShare();
  return (
    <>
      <FilesPage onOpen={open} onShare={share} />
      {viewer}
      {shareDialog}
    </>
  );
}
