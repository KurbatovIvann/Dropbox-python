import {
  createContext,
  useCallback,
  useContext,
  useId,
  useMemo,
  useRef,
  type ChangeEvent,
  type ReactNode,
} from "react";

import type { Destination, Uploads } from "./use-uploads";

interface UploadContent {
  /** Opens the file picker. */
  pick: () => void;
  /** Where the files go now. */
  to: Destination;
}

const UploadContext = createContext<UploadContent>({
  pick: () => undefined,
  to: { id: null, name: null },
});

export function useUpload(): UploadContent {
  return useContext(UploadContext);
}

interface UploadProviderProps {
  uploads: Uploads;
  to: Destination;
  children: ReactNode;
}

/** One file picker for every upload button on the page. */
export function UploadProvider({ uploads, to, children }: UploadProviderProps) {
  const input = useRef<HTMLInputElement>(null);
  const inputId = useId();
  const pick = useCallback(() => input.current?.click(), []);
  const content = useMemo(() => ({ pick, to }), [pick, to]);

  function onPick(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    // Reset so picking the same file again fires `change` again.
    event.target.value = "";
    if (files.length > 0) uploads.start({ files });
  }

  return (
    <UploadContext value={content}>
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
      {children}
    </UploadContext>
  );
}
