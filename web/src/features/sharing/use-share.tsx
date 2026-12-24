import { useState } from "react";

import type { FileItem } from "@/lib/api";

import { ShareDialog } from "./ShareDialog";

/** For the pages with files: `share` opens the dialog, which `shareDialog` puts on the page. */
export function useShare() {
  const [file, setFile] = useState<FileItem | null>(null);
  return {
    share: setFile,
    shareDialog: file && (
      <ShareDialog
        file={file}
        onClose={() => {
          setFile(null);
        }}
      />
    ),
  };
}
