export const FILE_KINDS = [
  "image",
  "document",
  "sheet",
  "video",
  "audio",
  "archive",
  "other",
] as const;
export type FileKind = (typeof FILE_KINDS)[number];

export const KIND_LABELS: Record<FileKind, string> = {
  image: "Images",
  document: "Documents",
  sheet: "Spreadsheets",
  video: "Video",
  audio: "Audio",
  archive: "Archives",
  other: "Other",
};

/** For one file; the labels above are for many. */
export const KIND_NAMES: Record<FileKind, string> = {
  image: "Image",
  document: "Document",
  sheet: "Spreadsheet",
  video: "Video",
  audio: "Audio",
  archive: "Archive",
  other: "File",
};

/** Full class names, so Tailwind finds them. */
export const KIND_BACKGROUND: Record<FileKind, string> = {
  image: "bg-kind-image",
  document: "bg-kind-document",
  sheet: "bg-kind-sheet",
  video: "bg-kind-video",
  audio: "bg-kind-audio",
  archive: "bg-kind-archive",
  other: "bg-kind-other",
};

const EXTENSIONS: Record<Exclude<FileKind, "other">, string> = {
  image: "png jpg jpeg gif webp avif svg heic heif bmp tif tiff ico",
  document: "pdf doc docx odt rtf txt md pages ppt pptx odp key epub html",
  sheet: "xls xlsx ods csv tsv numbers",
  video: "mp4 mov mkv webm avi m4v",
  audio: "mp3 m4a wav flac ogg opus aac",
  archive: "zip rar 7z tar gz tgz bz2 xz",
};

const KIND_BY_EXTENSION = new Map(
  FILE_KINDS.flatMap((kind) =>
    kind === "other"
      ? []
      : EXTENSIONS[kind].split(" ").map((extension) => [extension, kind] as const),
  ),
);

/** By extension first: browsers often send no type, or a generic one, for office files. */
export function fileKind(name: string, contentType: string | null): FileKind {
  const extension = /\.([^.]+)$/.exec(name)?.[1]?.toLowerCase();
  const known = extension ? KIND_BY_EXTENSION.get(extension) : undefined;
  if (known) return known;

  const [type] = (contentType ?? "").toLowerCase().split("/");
  if (type === "image" || type === "video" || type === "audio") return type;
  if (type === "text" || contentType === "application/pdf") return "document";
  if (contentType === "application/zip") return "archive";
  return "other";
}

/** What the browser may show in place. The server has the last word: `preview_type` there. */
export function previewKind(name: string, contentType: string | null): "image" | "pdf" | null {
  const extension = /\.([^.]*)$/.exec(name)?.[1]?.toLowerCase();
  const kind = extension ?? /^(?:image|application)\/([a-z]+)$/.exec(contentType ?? "")?.[1] ?? "";
  if (kind === "pdf") return "pdf";
  return ["png", "jpg", "jpeg", "gif", "webp", "avif"].includes(kind) ? "image" : null;
}
