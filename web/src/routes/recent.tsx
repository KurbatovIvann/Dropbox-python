import { createFileRoute } from "@tanstack/react-router";

import { filesQuery } from "@/features/files/queries";
import { RecentPage } from "@/features/files/RecentPage";
import { UploadHere } from "@/features/upload/UploadButton";

import { startLoading } from "./-start-loading";
import { useFileDialogs } from "./-use-file-dialogs";

export const Route = createFileRoute("/recent")({
  loader: ({ context }) => {
    startLoading(context.queryClient, filesQuery);
  },
  component: Recent,
});

function Recent() {
  const { open, share, dialogs } = useFileDialogs();
  return (
    <>
      <RecentPage onOpen={open} onShare={share} uploadHere={<UploadHere />} />
      {dialogs}
    </>
  );
}
