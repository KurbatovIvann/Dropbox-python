import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { FolderIcon } from "@/components/FileIcon";
import { ChevronIcon, NewFolderIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { useCloseDialog } from "@/components/ui/dialog";
import { Spinner } from "@/components/ui/spinner";
import { reasonOf } from "@/lib/api-error";
import { focusPageTitle } from "@/lib/focus";
import { cn } from "@/lib/utils";

import { useChangeItem, useCreateFolder, type Item } from "./actions";
import { NameForm } from "./NameForm";
import { folderQuery } from "./queries";

const TOP = { id: null, name: "Files" };

/** The tree of folders to pick the new place in. Each level loads when it is opened. */
export function MoveForm({ item }: { item: Item }) {
  const current = item.parent_id ?? null;
  const [target, setTarget] = useState(current);
  // Until the person says otherwise, the tree is open down to where the item is now.
  const way = useQuery({ ...folderQuery(current), enabled: current !== null });
  const above = way.data?.breadcrumbs.slice(0, -1).map(({ id }) => id) ?? [];
  const [toggled, setToggled] = useState<ReadonlyMap<string | null, boolean>>(new Map());
  const isOpen = (id: string | null) => toggled.get(id) ?? (id === null || above.includes(id));
  const [naming, setNaming] = useState(false);
  const change = useChangeItem(item.id);
  const createFolder = useCreateFolder();
  const close = useCloseDialog();
  const move = useMutation({
    mutationFn: () => change({ parent_id: target }),
    onSuccess: () => {
      close();
      focusPageTitle();
    },
  });

  function toggle(id: string | null, open: boolean) {
    setToggled((all) => new Map([...all, [id, open]]));
  }

  if (naming) {
    return (
      <NameForm
        action="Create folder"
        save={async (name) => {
          const folder = await createFolder(name, target);
          toggle(target, true);
          setTarget(folder.id);
        }}
        onDone={() => {
          setNaming(false);
        }}
      />
    );
  }
  return (
    <>
      <div className="-mt-4 mb-2 flex items-center justify-between gap-3">
        <p className="truncate text-muted-foreground">{item.name}</p>
        <Button
          variant="ghost"
          className="-mr-2 px-2"
          data-testid="move-new-folder"
          disabled={move.isPending}
          onClick={() => {
            setNaming(true);
          }}
        >
          <NewFolderIcon />
          New folder
        </Button>
      </div>
      <fieldset
        disabled={move.isPending}
        className="-mx-2 h-72 min-w-0 overflow-y-auto rounded-lg border px-2 py-1.5"
      >
        <legend className="sr-only">Folder</legend>
        <ul>
          <Branch
            folder={TOP}
            movedId={item.id}
            target={target}
            isOpen={isOpen}
            onPick={(id) => {
              setTarget(id);
              move.reset();
            }}
            onToggle={toggle}
          />
        </ul>
      </fieldset>
      {move.isError && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {reasonOf(move.error)}
        </p>
      )}
      <div className="mt-5 flex justify-end gap-2">
        <Button variant="outline" data-testid="move-cancel" onClick={close}>
          Cancel
        </Button>
        <Button
          data-testid="move-save"
          pending={move.isPending}
          disabled={target === current}
          onClick={() => {
            move.mutate();
          }}
        >
          Move here
        </Button>
      </div>
    </>
  );
}

interface BranchProps {
  folder: { id: string | null; name: string };
  /** A folder cannot go into itself, so it is left out with all below it. */
  movedId: string;
  target: string | null;
  isOpen: (id: string | null) => boolean;
  onPick: (id: string | null) => void;
  onToggle: (id: string | null, open: boolean) => void;
}

function Branch({ folder, ...rest }: BranchProps) {
  const { movedId, target, onPick, onToggle } = rest;
  const isOpen = rest.isOpen(folder.id);
  const isPicked = target === folder.id;
  const label = useRef<HTMLLabelElement>(null);
  const inside = useQuery({ ...folderQuery(folder.id), enabled: isOpen });
  const folders = inside.data?.folders.filter(({ id }) => id !== movedId);

  // The picked folder can come into the tree below what is visible.
  const wasPicked = useRef(isPicked);
  useEffect(() => {
    if (wasPicked.current) label.current?.scrollIntoView({ block: "nearest" });
  }, []);

  return (
    <li>
      <div className="flex items-center rounded-lg hover:bg-accent has-checked:bg-selected">
        <button
          type="button"
          aria-expanded={isOpen}
          aria-label={`Folders in ${folder.name}`}
          data-testid="move-toggle"
          className="flex size-11 shrink-0 items-center justify-center rounded-lg outline-none focus-visible:ring-[3px] focus-visible:ring-ring"
          onClick={() => {
            onToggle(folder.id, !isOpen);
          }}
        >
          <ChevronIcon className={cn("size-4", !isOpen && "-rotate-90")} />
        </button>
        <label
          ref={label}
          className="flex h-11 min-w-0 flex-1 cursor-pointer items-center gap-2.5 rounded-lg pr-3 has-focus-visible:ring-[3px] has-focus-visible:ring-ring"
        >
          <input
            type="radio"
            name="move-target"
            data-testid="move-target"
            className="sr-only"
            checked={isPicked}
            onChange={() => {
              onPick(folder.id);
            }}
          />
          <FolderIcon className="size-6" />
          <span className="truncate font-medium">{folder.name}</span>
        </label>
      </div>
      {isOpen && (
        <ul className="ml-5">
          {folders?.map((child) => (
            <Branch key={child.id} folder={child} {...rest} />
          ))}
          {folders?.length !== 0 && !inside.isPending ? null : (
            <li className="py-2 pl-11 text-sm text-muted-foreground">
              {inside.isPending ? (
                <span className="flex animate-appear items-center gap-2.5">
                  <Spinner className="size-4" /> Loading
                </span>
              ) : (
                "No folders here"
              )}
            </li>
          )}
          {inside.isError && (
            <li role="alert" className="py-2 pl-11 text-sm text-destructive">
              {reasonOf(inside.error)}
            </li>
          )}
        </ul>
      )}
    </li>
  );
}
