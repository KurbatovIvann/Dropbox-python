import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { FileIcon } from "@/components/FileIcon";
import { useNotify } from "@/components/Notice";
import { Page } from "@/components/Page";
import { Centered, LoadFailed, Loading, RowsSkeleton } from "@/components/page-states";
import { Button } from "@/components/ui/button";
import { reasonOf } from "@/lib/api-error";
import { fileKind } from "@/lib/file-kind";
import { focusPageTitle } from "@/lib/focus";
import { formatDate } from "@/lib/format";

import { CopyButton } from "./CopyButton";
import { linksQuery, turnOffLink, whyStopped, type SharedLink } from "./queries";

/** `/links`: every link that works now. */
export function SharedLinksPage() {
  const links = useQuery(linksQuery);
  const items = links.data ?? [];
  return (
    <Page
      title="Shared links"
      note={
        items.length > 0 && (
          <p className="text-muted-foreground" data-testid="links-summary">
            {items.length === 1 ? "1 active link" : `${String(items.length)} active links`}
          </p>
        )
      }
    >
      {links.isPending && (
        <Loading label="Loading links" name="links">
          <RowsSkeleton />
        </Loading>
      )}
      {links.isError && (
        <LoadFailed
          title="Could not load your links."
          name="links"
          error={links.error}
          retrying={links.isFetching}
          onRetry={() => void links.refetch()}
        />
      )}
      {links.isSuccess && items.length === 0 && (
        <Centered>
          <h2 className="font-display text-2xl font-semibold tracking-tight">No shared links</h2>
          <p className="max-w-sm text-muted-foreground">
            To show a file to someone without an account, choose “Share link” in its menu.
          </p>
        </Centered>
      )}
      {items.length > 0 && (
        <>
          <p className="text-muted-foreground">
            Anyone with a link can see and download that one file until the link expires or you turn
            it off.
          </p>
          <LinksTable items={items} />
        </>
      )}
    </Page>
  );
}

/** As in the file table: without room for columns, everything drops under the name. */
function LinksTable({ items }: { items: SharedLink[] }) {
  return (
    <table className="w-full table-fixed max-xl:block" data-testid="links-table">
      <colgroup className="max-xl:hidden">
        <col />
        <col className="w-40" />
        <col className="w-32" />
        <col className="w-64" />
      </colgroup>
      <thead className="border-b text-left text-sm text-muted-foreground max-xl:sr-only">
        <tr>
          <th scope="col" className="h-9 px-2 font-medium">
            File
          </th>
          <th scope="col" className="px-2 text-right font-medium">
            Expires
          </th>
          <th scope="col" className="px-2 text-right font-medium">
            Downloads
          </th>
          <th scope="col">
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody className="max-xl:block">
        {items.map((link) => (
          <LinkRow key={link.id} link={link} />
        ))}
      </tbody>
    </table>
  );
}

function LinkRow({ link }: { link: SharedLink }) {
  const stopped = whyStopped(link);
  return (
    <tr
      data-testid="link-row"
      className="border-b max-xl:relative max-xl:flex max-xl:flex-wrap max-xl:gap-x-2.5 max-xl:py-2.5 max-xl:pl-12 xl:h-16"
    >
      <td className="font-medium max-xl:w-full xl:px-2" title={link.name}>
        <div className="flex items-center gap-3.5">
          <FileIcon
            kind={fileKind(link.name, link.content_type)}
            className="max-xl:absolute max-xl:top-3.5 max-xl:left-0"
          />
          <span className="truncate">{link.name}</span>
          {stopped && (
            <span className="shrink-0 text-sm font-normal text-destructive">{stopped.short}</span>
          )}
        </div>
      </td>
      <td className="text-muted-foreground max-xl:text-sm xl:px-2 xl:text-right">
        <span className="xl:hidden">Until </span>
        <time dateTime={link.expires_at}>{formatDate(link.expires_at)}</time>
      </td>
      <td className="text-muted-foreground tabular-nums max-xl:text-sm xl:px-2 xl:text-right">
        {link.download_count}
        <span className="xl:hidden">{link.download_count === 1 ? " download" : " downloads"}</span>
      </td>
      <td className="max-xl:mt-2 max-xl:w-full">
        <div className="flex items-center gap-1 xl:justify-end">
          <CopyButton link={link} variant="outline" label={`Copy the link to ${link.name}`} />
          <TurnOff link={link} />
        </div>
      </td>
    </tr>
  );
}

function TurnOff({ link }: { link: SharedLink }) {
  const queryClient = useQueryClient();
  const notify = useNotify();
  const off = useMutation({
    mutationFn: () => turnOffLink(link.id),
    onSuccess: () => {
      queryClient.setQueryData(linksQuery.queryKey, (all) =>
        all?.filter((other) => other.id !== link.id),
      );
      void queryClient.invalidateQueries({ queryKey: linksQuery.queryKey });
      notify({ text: `The link to “${link.name}” no longer works.` });
      focusPageTitle();
    },
    onError: (error) => {
      notify({
        text: `Could not turn off the link to “${link.name}”. ${reasonOf(error)}`,
        isError: true,
      });
    },
  });
  return (
    <Button
      variant="ghost"
      className="text-destructive"
      aria-label={`Turn off the link to ${link.name}`}
      data-testid="link-off"
      pending={off.isPending}
      onClick={() => {
        off.mutate();
      }}
    >
      Turn off
    </Button>
  );
}
