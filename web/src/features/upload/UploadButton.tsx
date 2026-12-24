import { UploadIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";

import { useUpload } from "./upload-context";

/**
 * The main action of a folder. More files can join while others are on their way. On a phone it
 * floats above the page, within reach of the thumb.
 */
export function UploadButton() {
  const { pick, folderName } = useUpload();
  return (
    <Button
      data-testid="upload-button"
      title={folderName === null ? undefined : `Upload to ${folderName}`}
      className="max-md:fixed max-md:right-4 max-md:bottom-20 max-md:z-10 max-md:h-13 max-md:rounded-full max-md:px-5 max-md:shadow-lg"
      onClick={pick}
    >
      <UploadIcon />
      Upload
    </Button>
  );
}

/** For a page without files: how to add some, and where they go. */
export function UploadHere() {
  const { pick, folderName } = useUpload();
  return (
    <>
      <p className="max-w-sm text-muted-foreground">
        <span className="pointer-coarse:hidden">Drop files here, or choose them. </span>
        Files go to{" "}
        <strong className="font-semibold wrap-anywhere text-foreground">
          {folderName ?? "this folder"}
        </strong>
        , up to 100 MB each.
      </p>
      <Button
        variant="outline"
        // On a phone it stands in for the floating button.
        className="mt-2 max-md:border-transparent max-md:bg-primary max-md:text-primary-foreground"
        data-testid="upload-here"
        onClick={pick}
      >
        <UploadIcon />
        Choose files
      </Button>
    </>
  );
}
