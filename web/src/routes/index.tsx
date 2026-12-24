import { createFileRoute } from "@tanstack/react-router";

import { folderQuery } from "@/features/files/queries";
import { FilesPage } from "@/features/files/FilesPage";
import { UploadButton, UploadHere } from "@/features/upload/UploadButton";

import { startLoading } from "./-start-loading";
import { useFileDialogs } from "./-use-file-dialogs";

export const Route = createFileRoute("/")({
  loader: ({ context }) => {
    startLoading(context.queryClient, folderQuery(null));
  },
  component: Files,
});

function Files() {
  const { open, share, dialogs } = useFileDialogs();
  return (
    <>
      <FilesPage
        onOpen={open}
        onShare={share}
        upload={<UploadButton />}
        uploadHere={<UploadHere />}
      />
      {dialogs}
    </>
  );
}
