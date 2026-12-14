import { useQueryClient } from "@tanstack/react-query";
import { createFileRoute } from "@tanstack/react-router";
import { useCallback } from "react";

import { FilesPage } from "@/features/files/FilesPage";
import { addUploadedFile } from "@/features/files/queries";
import { UploadButton, UploadStatusList } from "@/features/upload/UploadControls";
import { useUploads } from "@/features/upload/use-uploads";
import type { FileItem } from "@/lib/api";

export const Route = createFileRoute("/")({
  component: HomeRoute,
});

/** The route wires the two features together: a finished upload lands in the file list. */
function HomeRoute() {
  const queryClient = useQueryClient();
  const onUploaded = useCallback(
    (file: FileItem) => void addUploadedFile(queryClient, file),
    [queryClient],
  );
  const uploads = useUploads(onUploaded);

  return (
    <FilesPage
      actions={<UploadButton uploads={uploads} />}
      status={<UploadStatusList uploads={uploads} />}
    />
  );
}
