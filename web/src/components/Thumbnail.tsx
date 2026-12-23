import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { FileIcon } from "@/components/FileIcon";
import type { FileItem } from "@/lib/api";
import { fileKind, previewKind } from "@/lib/file-kind";
import { previewQuery } from "@/lib/file-links";

/** The whole picture is loaded for its tile, so bigger ones keep the icon. */
const MAX_BYTES = 5 * 1024 * 1024;

/** What a tile shows: the picture itself once it comes into view, or the icon of its kind. */
export function Thumbnail({ file }: { file: FileItem }) {
  const isPicture = previewKind(file.name, file.content_type) === "image" && file.size <= MAX_BYTES;
  const box = useRef<HTMLDivElement>(null);
  const [isSeen, setIsSeen] = useState(false);
  // The link that failed, not the file: an old link fails, and the next one works.
  const [brokenUrl, setBrokenUrl] = useState<string>();
  const { data: url } = useQuery({ ...previewQuery(file.id), enabled: isPicture && isSeen });

  useEffect(() => {
    if (!isPicture || !box.current) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        setIsSeen(true);
        observer.disconnect();
      },
      { rootMargin: "200px" },
    );
    observer.observe(box.current);
    return () => {
      observer.disconnect();
    };
  }, [isPicture]);

  return (
    <div
      ref={box}
      className="flex h-32 items-center justify-center overflow-hidden rounded-xl bg-secondary md:h-40"
    >
      {url && url !== brokenUrl ? (
        <img
          src={url}
          alt=""
          data-testid="thumbnail"
          className="size-full object-cover"
          onError={() => {
            setBrokenUrl(url);
          }}
        />
      ) : (
        <FileIcon kind={fileKind(file.name, file.content_type)} className="size-16" />
      )}
    </div>
  );
}
