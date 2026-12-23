import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { NewFolderIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { Dialog, useCloseDialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, apiJson, type FolderItem } from "@/lib/api";

import { foldersQueryKey } from "./queries";

/** The button and its dialog. The folder lands in `parentId`; null is the top level. */
export function NewFolder({ parentId }: { parentId: string | null }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button
        variant="outline"
        className="max-md:w-11 max-md:px-0"
        data-testid="new-folder"
        onClick={() => {
          setOpen(true);
        }}
      >
        <NewFolderIcon />
        <span className="max-md:sr-only">New folder</span>
      </Button>
      {open && (
        <Dialog
          title="New folder"
          onClose={() => {
            setOpen(false);
          }}
        >
          <NameForm parentId={parentId} />
        </Dialog>
      )}
    </>
  );
}

function NameForm({ parentId }: { parentId: string | null }) {
  const close = useCloseDialog();
  const [name, setName] = useState("");
  const queryClient = useQueryClient();
  const create = useMutation({
    mutationFn: () =>
      apiJson<FolderItem>("/folders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: name.trim(), parent_id: parentId }),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: foldersQueryKey });
      close();
    },
  });

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!create.isPending) create.mutate();
      }}
    >
      <Label htmlFor="folder-name" className="mb-2">
        Name
      </Label>
      <Input
        id="folder-name"
        data-testid="folder-name"
        autoComplete="off"
        required
        pattern=".*\S.*"
        title="At least one character"
        maxLength={255}
        value={name}
        aria-invalid={create.isError}
        aria-describedby={create.isError ? "folder-name-error" : undefined}
        onChange={(event) => {
          setName(event.target.value);
          create.reset();
        }}
      />
      {create.isError && (
        <p id="folder-name-error" role="alert" className="mt-2 text-sm text-destructive">
          {create.error instanceof ApiError
            ? create.error.message
            : "Could not reach the server. Try again."}
        </p>
      )}
      <div className="mt-6 flex justify-end gap-2">
        <Button type="button" variant="outline" data-testid="folder-cancel" onClick={close}>
          Cancel
        </Button>
        <Button type="submit" data-testid="folder-create" disabled={create.isPending}>
          Create folder
        </Button>
      </div>
    </form>
  );
}
