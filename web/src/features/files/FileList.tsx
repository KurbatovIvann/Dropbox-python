import { FileIcon } from "@/components/FileIcon";
import type { FileItem } from "@/lib/api";
import { fileKind } from "@/lib/file-kind";

import { formatSize, formatUploadedAt } from "./format";

/** One table for both widths: on a phone the size and the date drop under the name. */
export function FileTable({ items }: { items: FileItem[] }) {
  return (
    <table className="w-full table-fixed max-md:block" data-testid="files-table">
      <thead className="border-b text-left text-sm text-muted-foreground max-md:sr-only">
        <tr>
          <th scope="col" className="h-9 px-2 font-medium">
            Name
          </th>
          <th scope="col" className="w-28 px-2 text-right font-medium">
            Size
          </th>
          <th scope="col" className="w-60 px-2 text-right font-medium">
            Added
          </th>
        </tr>
      </thead>
      <tbody className="max-md:block">
        {items.map((file) => (
          <tr
            key={file.id}
            data-testid="file-row"
            className="border-b hover:bg-accent max-md:relative max-md:flex max-md:flex-wrap max-md:gap-x-3 max-md:py-2.5 max-md:pl-12 md:h-14"
          >
            <td className="font-medium max-md:w-full md:px-2" title={file.name}>
              <div className="flex items-center gap-3.5">
                <FileIcon
                  kind={fileKind(file.name, file.content_type)}
                  className="max-md:absolute max-md:top-3.5 max-md:left-0"
                />
                <span className="truncate">{file.name}</span>
              </div>
            </td>
            <td className="text-muted-foreground tabular-nums max-md:text-sm md:px-2 md:text-right">
              {formatSize(file.size)}
            </td>
            <td className="text-muted-foreground max-md:text-sm md:px-2 md:text-right">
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
      className="grid grid-cols-2 gap-x-4 gap-y-6 md:grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] md:gap-x-5"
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
