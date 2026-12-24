import { useShare } from "@/features/sharing/use-share";
import { useViewer } from "@/features/viewer/use-viewer";

/** What every page with files needs: opening one, sharing one, and the dialogs of both. */
export function useFileDialogs() {
  const { open, viewer } = useViewer();
  const { share, shareDialog } = useShare();
  return {
    open,
    share,
    dialogs: (
      <>
        {viewer}
        {shareDialog}
      </>
    ),
  };
}
