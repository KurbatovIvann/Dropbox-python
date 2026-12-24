import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { TrashIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { Dialog, useCloseDialog } from "@/components/ui/dialog";
import { reasonOf } from "@/lib/api-error";
import { focusPageTitle } from "@/lib/focus";

import { deleteForever, trashQuery, type TrashedItem } from "./queries";

/** The button of one item, with the question behind it. */
export function DeleteItem({ item }: { item: TrashedItem }) {
  const [asks, setAsks] = useState(false);
  return (
    <>
      <Button
        variant="ghost"
        size="icon"
        className="text-destructive"
        aria-label={`Delete ${item.name} forever`}
        title="Delete forever"
        data-testid="trash-delete"
        onClick={() => {
          setAsks(true);
        }}
      >
        <TrashIcon />
      </Button>
      {asks && (
        <Dialog
          title="Delete forever?"
          onClose={() => {
            setAsks(false);
          }}
        >
          <Question id={item.id}>
            “{item.name}”{item.kind === "folder" && " and everything in it"} will be gone. Nobody
            can bring it back.
          </Question>
        </Dialog>
      )}
    </>
  );
}

export function EmptyTrash({ count }: { count: number }) {
  const [asks, setAsks] = useState(false);
  return (
    <>
      <Button
        variant="outline"
        className="text-destructive hover:text-destructive"
        data-testid="trash-empty"
        onClick={() => {
          setAsks(true);
        }}
      >
        <TrashIcon />
        Empty trash
      </Button>
      {asks && (
        <Dialog
          title="Empty trash?"
          onClose={() => {
            setAsks(false);
          }}
        >
          <Question id={null}>
            {count === 1
              ? "The item in trash will be gone. Nobody can bring it back."
              : `All ${String(count)} items in trash will be gone. Nobody can bring them back.`}
          </Question>
        </Dialog>
      )}
    </>
  );
}

function Question({ id, children }: { id: string | null; children: ReactNode }) {
  const queryClient = useQueryClient();
  const close = useCloseDialog();
  const deleting = useMutation({
    mutationFn: () => deleteForever(id),
    onSuccess: () => {
      queryClient.setQueryData(trashQuery.queryKey, (items) =>
        id === null ? [] : items?.filter((item) => item.id !== id),
      );
      close();
      void queryClient.invalidateQueries();
      focusPageTitle();
    },
    // A part may be gone already.
    onError: () => queryClient.invalidateQueries(),
  });
  return (
    <>
      <p className="wrap-anywhere text-muted-foreground">{children}</p>
      {deleting.isError && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {reasonOf(deleting.error)}
        </p>
      )}
      <div className="mt-6 flex justify-end gap-2">
        <Button variant="outline" data-testid="delete-cancel" onClick={close}>
          {/* What the server has begun it also finishes. */}
          {deleting.isPending ? "Close" : "Cancel"}
        </Button>
        <Button
          variant="destructive"
          data-testid="delete-confirm"
          pending={deleting.isPending}
          onClick={() => {
            deleting.mutate();
          }}
        >
          Delete forever
        </Button>
      </div>
    </>
  );
}
