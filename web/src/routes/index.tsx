import { createFileRoute } from "@tanstack/react-router";

import { FilesPage } from "@/features/files/FilesPage";
import { useShare } from "@/features/sharing/use-share";

export const Route = createFileRoute("/")({
  component: Files,
});

function Files() {
  const { share, shareDialog } = useShare();
  return (
    <>
      <FilesPage onShare={share} />
      {shareDialog}
    </>
  );
}
