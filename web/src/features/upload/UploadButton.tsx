import { useId, useRef, type ChangeEvent } from "react";

import { UploadIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";

import type { Uploads } from "./use-uploads";

/** Opens the file picker. More files can join while others are on their way. */
export function UploadButton({ uploads }: { uploads: Uploads }) {
  const input = useRef<HTMLInputElement>(null);
  const inputId = useId();

  function onPick(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    // Reset so picking the same file again fires `change` again.
    event.target.value = "";
    if (files.length > 0) uploads.start({ files });
  }

  return (
    <>
      <label htmlFor={inputId} className="sr-only">
        Choose files to upload
      </label>
      <input
        ref={input}
        id={inputId}
        type="file"
        multiple
        className="hidden"
        data-testid="upload-input"
        onChange={onPick}
      />
      <Button
        data-testid="upload-button"
        className="max-md:h-13 max-md:rounded-full max-md:px-5 max-md:shadow-lg"
        onClick={() => input.current?.click()}
      >
        <UploadIcon />
        Upload
      </Button>
    </>
  );
}
