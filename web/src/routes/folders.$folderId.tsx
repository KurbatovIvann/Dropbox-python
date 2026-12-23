import { createFileRoute } from "@tanstack/react-router";

import { FilesPage } from "@/features/files/FilesPage";

export const Route = createFileRoute("/folders/$folderId")({
  component: Folder,
});

function Folder() {
  const { folderId } = Route.useParams();
  return <FilesPage key={folderId} folderId={folderId} />;
}
