import { createFileRoute } from "@tanstack/react-router";

import { FilesPage } from "@/features/files/FilesPage";
import { useShare } from "@/features/sharing/use-share";

export const Route = createFileRoute("/folders/$folderId")({
  component: Folder,
});

function Folder() {
  const { folderId } = Route.useParams();
  const { share, shareDialog } = useShare();
  return (
    <>
      <FilesPage key={folderId} folderId={folderId} onShare={share} />
      {shareDialog}
    </>
  );
}
