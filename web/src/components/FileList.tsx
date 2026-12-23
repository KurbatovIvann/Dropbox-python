import { FileIcon } from "@/components/FileIcon";
import type { FileItem } from "@/lib/api";
import { fileKind } from "@/lib/file-kind";
import { formatSize, formatUploadedAt } from "@/lib/format";
import { cn } from "@/lib/utils";

interface FileTableProps {
  items: (FileItem & { folder?: { name: string } | null })[];
  /** For a table under its own heading: the column names stay for screen readers only. */
  hideHead?: boolean;
  /** For search results: marks this text in the names and says which folder a file is in. */
  foundText?: string;
}

/**
 * One table for both widths: without room for columns, the size and the date drop under the name.
 * That is up to `lg`, because the sidebar takes its share from `md` on.
 */
export function FileTable({ items, hideHead, foundText }: FileTableProps) {
  return (
    <table className="w-full table-fixed max-lg:block" data-testid="files-table">
      <colgroup className="max-lg:hidden">
        <col />
        {foundText && <col className="w-44" />}
        <col className="w-28" />
        <col className="w-60" />
      </colgroup>
      <thead
        className={cn(
          "border-b text-left text-sm text-muted-foreground max-lg:sr-only",
          hideHead && "sr-only",
        )}
      >
        <tr>
          <th scope="col" className="h-9 px-2 font-medium">
            Name
          </th>
          {foundText && (
            <th scope="col" className="px-2 font-medium">
              In
            </th>
          )}
          <th scope="col" className="px-2 text-right font-medium">
            Size
          </th>
          <th scope="col" className="px-2 text-right font-medium">
            Added
          </th>
        </tr>
      </thead>
      <tbody className="max-lg:block">
        {items.map((file) => (
          <tr
            key={file.id}
            data-testid="file-row"
            className="border-b hover:bg-accent max-lg:relative max-lg:flex max-lg:flex-wrap max-lg:gap-x-3 max-lg:py-2.5 max-lg:pl-12 lg:h-14"
          >
            <td className="font-medium max-lg:w-full lg:px-2" title={file.name}>
              <div className="flex items-center gap-3.5">
                <FileIcon
                  kind={fileKind(file.name, file.content_type)}
                  className="max-lg:absolute max-lg:top-3.5 max-lg:left-0"
                />
                <span className="truncate">
                  {foundText ? <Marked name={file.name} text={foundText} /> : file.name}
                </span>
              </div>
            </td>
            {foundText && (
              <td className="truncate text-muted-foreground max-lg:order-last max-lg:text-sm lg:px-2">
                <span className="lg:hidden">In </span>
                {file.folder?.name ?? "Files"}
              </td>
            )}
            <td className="text-muted-foreground tabular-nums max-lg:text-sm lg:px-2 lg:text-right">
              {formatSize(file.size)}
            </td>
            <td className="text-muted-foreground max-lg:text-sm lg:px-2 lg:text-right">
              <time dateTime={file.created_at}>{formatUploadedAt(file.created_at)}</time>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function FileGrid({ items }: { items: FileItem[] }) {
  return (
    <ul
      data-testid="files-grid"
      className="grid grid-cols-2 gap-x-4 gap-y-6 md:grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] md:gap-x-5 lg:grid-cols-[repeat(auto-fill,minmax(13rem,1fr))]"
    >
      {items.map((file) => (
        <li key={file.id} data-testid="file-tile" className="min-w-0">
          <div className="flex h-32 items-center justify-center rounded-xl bg-secondary md:h-40">
            <FileIcon kind={fileKind(file.name, file.content_type)} className="size-16" />
          </div>
          <p className="mt-2.5 truncate font-medium" title={file.name}>
            {file.name}
          </p>
          <p className="truncate text-sm text-muted-foreground">
            {formatSize(file.size)},{" "}
            <time dateTime={file.created_at}>{formatUploadedAt(file.created_at)}</time>
          </p>
        </li>
      ))}
    </ul>
  );
}

/** The name with every occurrence of `text` marked, as the server matches it: case-blind, NFC. */
function Marked({ name, text }: { name: string; text: string }) {
  const literal = text.normalize("NFC").replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&");
  // A group in the pattern keeps the matches, at the odd places.
  return name
    .normalize("NFC")
    .split(new RegExp(`(${literal})`, "giu"))
    .map((part, index) =>
      index % 2 === 1 ? (
        <mark key={index} className="rounded-[3px] bg-selected text-inherit">
          {part}
        </mark>
      ) : (
        part
      ),
    );
}
