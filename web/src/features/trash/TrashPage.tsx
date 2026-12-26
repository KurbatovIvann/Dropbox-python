import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { FileIcon, FolderIcon } from "@/components/FileIcon";
import { RestoreIcon } from "@/components/icons";
import { useNotify } from "@/components/Notice";
import { Page } from "@/components/Page";
import { Centered, LoadFailed, Loading, RowsSkeleton } from "@/components/page-states";
import { Button } from "@/components/ui/button";
import { reasonOf } from "@/lib/api-error";
import { fileKind } from "@/lib/file-kind";
import { focusPageTitle } from "@/lib/focus";
import { formatDate, formatFileCount, formatSize, formatTimeLeft } from "@/lib/format";
import { meQuery } from "@/lib/me";
import { LEAVING, useStaying, type Leaving } from "@/lib/leaving";
import { restoreItem } from "@/lib/trash";

import { DeleteItem, EmptyTrash } from "./DeleteForever";
import { trashQuery, type TrashedItem } from "./queries";

const NOTHING: TrashedItem[] = [];

/** `/trash`: what can still come back, and for how long. */
export function TrashPage() {
  const trash = useQuery(trashQuery);
  const quota = useQuery(meQuery).data?.quota_bytes;
  const items = useStaying(trash.data ?? NOTHING);
  const size = items.reduce((sum, item) => sum + item.size, 0);
  return (
    <Page
      title="Trash"
      note={
        items.length > 0 && (
          <p className="text-muted-foreground tabular-nums" data-testid="trash-summary">
            {items.length === 1 ? "1 item" : `${items.length} items`}, {formatSize(size)}. It still
            counts toward your {quota ? formatSize(quota) : "space"}.
          </p>
        )
      }
      actions={items.length > 0 && <EmptyTrash count={items.length} />}
    >
      {trash.isPending && (
        <Loading label="Loading trash" name="trash">
          <RowsSkeleton />
        </Loading>
      )}
      {trash.isError && (
        <LoadFailed
          title="Could not load your trash."
          name="trash"
          error={trash.error}
          retrying={trash.isFetching}
          onRetry={() => void trash.refetch()}
        />
      )}
      {trash.isSuccess && items.length === 0 && (
        <Centered>
          <h2 className="font-display text-2xl font-semibold tracking-tight">Trash is empty</h2>
          <p className="max-w-sm text-muted-foreground">
            What you move to trash waits here for 30 days, in case you want it back.
          </p>
        </Centered>
      )}
      {items.length > 0 && (
        <>
          <p className="text-muted-foreground">
            Items are deleted forever 30 days after you move them here.
          </p>
          <TrashTable items={items} />
        </>
      )}
    </Page>
  );
}

/** As in the file table: without room for columns, everything drops under the name. */
function TrashTable({ items }: { items: TrashedItem[] }) {
  return (
    <table className="w-full table-fixed max-xl:block" data-testid="trash-table">
      <colgroup className="max-xl:hidden">
        <col />
        <col className="w-28" />
        <col className="w-36" />
        <col className="w-28" />
        <col className="w-48" />
      </colgroup>
      <thead className="border-b text-left text-sm text-muted-foreground max-xl:sr-only">
        <tr>
          <th scope="col" className="h-9 px-2 font-medium">
            Name
          </th>
          <th scope="col" className="px-2 text-right font-medium">
            Size
          </th>
          <th scope="col" className="px-2 text-right font-medium">
            Deleted
          </th>
          <th scope="col" className="px-2 text-right font-medium">
            Time left
          </th>
          <th scope="col">
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody className="max-xl:block">
        {items.map((item) => (
          <TrashRow key={item.id} item={item} />
        ))}
      </tbody>
    </table>
  );
}

function TrashRow({ item }: { item: TrashedItem }) {
  return (
    <tr
      data-testid="trash-row"
      className="border-b max-xl:relative max-xl:flex max-xl:flex-wrap max-xl:gap-x-2.5 max-xl:py-2.5 max-xl:pr-24 max-xl:pl-12 xl:h-16"
    >
      <td className="max-xl:w-full xl:px-2">
        <div className="flex items-center gap-3.5">
          <span className="max-xl:absolute max-xl:top-3.5 max-xl:left-0">
            {item.kind === "folder" ? (
              <FolderIcon />
            ) : (
              <FileIcon kind={fileKind(item.name, item.content_type)} />
            )}
          </span>
          <div className="min-w-0">
            <p className="truncate font-medium" title={item.name}>
              {item.name}
            </p>
            <p className="truncate text-sm text-muted-foreground">
              From {item.folder_name ?? "Files"}
              {item.kind === "folder" && `, ${formatFileCount(item.file_count)}`}
            </p>
          </div>
        </div>
      </td>
      <td className="text-muted-foreground tabular-nums max-xl:text-sm xl:px-2 xl:text-right">
        {formatSize(item.size)}
      </td>
      <td className="text-muted-foreground max-xl:hidden xl:px-2 xl:text-right">
        <time dateTime={item.trashed_at}>{formatDate(item.trashed_at)}</time>
      </td>
      <td className="text-muted-foreground max-xl:text-sm xl:px-2 xl:text-right">
        {item.deleting ? "Not fully deleted" : formatTimeLeft(item.delete_at)}
        {!item.deleting && <span className="xl:hidden"> left</span>}
      </td>
      <td className="max-xl:absolute max-xl:top-2.5 max-xl:-right-3">
        <div className="flex items-center justify-end">
          {!item.deleting && <Restore item={item} />}
          <DeleteItem item={item} />
        </div>
      </td>
    </tr>
  );
}

function Restore({ item }: { item: TrashedItem }) {
  const queryClient = useQueryClient();
  const notify = useNotify();
  const restoring = useMutation({
    mutationKey: LEAVING,
    mutationFn: ({ id }: Leaving) => restoreItem(id),
    onMutate: () => {
      const replaceNotice = notify({ text: `Restoring “${item.name}”…`, isBusy: true });
      focusPageTitle();
      return replaceNotice;
    },
    onSuccess: async ({ name, parent_id }, _item, replaceNotice) => {
      const folder = parent_id === null ? null : item.folder_name;
      replaceNotice({ text: `“${name}” is back in ${folder ?? "Files"}.` });
      await queryClient.invalidateQueries();
    },
    onError: (error, _item, replaceNotice = notify) => {
      replaceNotice({
        text: `Could not restore “${item.name}”. ${reasonOf(error)}`,
        isError: true,
      });
      void queryClient.invalidateQueries(trashQuery);
    },
  });
  return (
    <Button
      variant="outline"
      className="max-xl:size-11 max-xl:border-0 max-xl:px-0"
      aria-label={`Restore ${item.name}`}
      title="Restore"
      data-testid="trash-restore"
      pending={restoring.isPending}
      onClick={() => {
        restoring.mutate({ id: item.id });
      }}
    >
      <RestoreIcon />
      <span className="max-xl:hidden">Restore</span>
    </Button>
  );
}
