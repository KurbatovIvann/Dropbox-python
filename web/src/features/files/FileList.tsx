import { FileIcon } from "@/components/FileIcon";
import type { FileItem } from "@/lib/api";
import { fileKind } from "@/lib/file-kind";

import { formatSize, formatUploadedAt } from "./format";

/**
 * One table for both widths: without room for columns, the size and the date drop under the name.
 * That is up to `lg`, because the sidebar takes its share from `md` on.
 */
export function FileTable({ items }: { items: FileItem[] }) {
  return (
    <table className="w-full table-fixed max-lg:block" data-testid="files-table">
      <thead className="border-b text-left text-sm text-muted-foreground max-lg:sr-only">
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
                <span className="truncate">{file.name}</span>
              </div>
            </td>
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
