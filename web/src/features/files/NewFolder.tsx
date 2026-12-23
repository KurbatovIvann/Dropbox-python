import { useState } from "react";

import { NewFolderIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { Dialog, useCloseDialog } from "@/components/ui/dialog";

import { useCreateFolder } from "./actions";
import { NameForm } from "./NameForm";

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
          <NewFolderForm parentId={parentId} />
        </Dialog>
      )}
    </>
  );
}

function NewFolderForm({ parentId }: { parentId: string | null }) {
  const createFolder = useCreateFolder();
  return (
    <NameForm
      action="Create folder"
      save={(name) => createFolder(name, parentId)}
      onDone={useCloseDialog()}
    />
  );
}
