import { createFileRoute } from "@tanstack/react-router";

import { folderQuery } from "@/features/files/queries";
import { FilesPage } from "@/features/files/FilesPage";
import { UploadButton, UploadHere } from "@/features/upload/UploadButton";

import { startLoading } from "./-start-loading";
import { useFileDialogs } from "./-use-file-dialogs";

export const Route = createFileRoute("/folders/$folderId")({
  loader: ({ context, params }) => {
    startLoading(context.queryClient, folderQuery(params.folderId));
  },
  component: Folder,
});

function Folder() {
  const { folderId } = Route.useParams();
  const { open, share, dialogs } = useFileDialogs();
  return (
    <>
      <FilesPage
        key={folderId}
        folderId={folderId}
        onOpen={open}
        onShare={share}
        upload={<UploadButton />}
        uploadHere={<UploadHere />}
      />
      {dialogs}
    </>
  );
}
