import { KIND_BACKGROUND, KIND_LABELS, type FileKind } from "@/lib/file-kind";
import { formatSize } from "@/lib/format";
import { cn } from "@/lib/utils";

import type { KindGroup } from "./storage-strip";

interface StorageStripProps {
  groups: KindGroup[];
  /** What else the width stands for, in bytes. */
  trash?: number;
  free?: number;
  /** The kind the list is narrowed down to. */
  selected: FileKind | null;
  onSelect: (kind: FileKind | null) => void;
}

/** Every file is a slice as wide as its bytes, coloured by kind. The legend filters the list. */
export function StorageStrip({
  groups,
  trash = 0,
  free = 0,
  selected,
  onSelect,
}: StorageStripProps) {
  const summary = [
    ...groups.map((group) => `${KIND_LABELS[group.kind]} ${formatSize(group.size)}`),
    ...(trash > 0 ? [`Trash ${formatSize(trash)}`] : []),
    ...(free > 0 ? [`Free ${formatSize(free)}`] : []),
  ].join(", ");
  return (
    <div className="flex flex-col gap-1.5">
      <div
        role="img"
        aria-label={`Space by kind: ${summary}`}
        data-testid="storage-strip"
        className="flex h-7 gap-[3px] overflow-hidden rounded-lg bg-muted md:h-11"
      >
        {groups.map((group) => (
          <div
            key={group.kind}
            className={cn(
              "flex min-w-1.5 gap-px transition-opacity motion-reduce:transition-none",
              selected && selected !== group.kind && "opacity-25",
            )}
            style={{ flex: `${String(group.size)} 1 0` }}
          >
            {group.slices.map((size, index) => (
              <div
                key={index}
                className={cn("min-w-px", KIND_BACKGROUND[group.kind])}
                style={{ flex: `${String(size)} 1 0` }}
              />
            ))}
          </div>
        ))}
        {trash > 0 && (
          <div
            data-testid="strip-trash"
            className={cn("min-w-1.5 bg-muted-foreground/40", selected && "opacity-25")}
            style={{ flex: `${String(trash)} 1 0` }}
          />
        )}
        {free > 0 && <div style={{ flex: `${String(free)} 1 0` }} />}
      </div>
      {/* One row that scrolls on a phone, so the files start higher. The padding keeps focus rings. */}
      <div
        role="group"
        aria-label="Show only"
        className="-mx-5 flex gap-x-1 px-2.5 max-md:overflow-x-auto max-md:py-1 md:-mx-2.5 md:flex-wrap md:px-0"
      >
        {groups.map(({ kind, size }) => (
          <button
            key={kind}
            type="button"
            aria-pressed={selected === kind}
            data-testid={`kind-${kind}`}
            className="flex h-11 shrink-0 items-center gap-2 rounded-lg px-2.5 text-sm font-medium outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring aria-pressed:bg-selected"
            onClick={() => {
              onSelect(selected === kind ? null : kind);
            }}
          >
            <span className={cn("size-2.5 rounded-[3px]", KIND_BACKGROUND[kind])} />
            {KIND_LABELS[kind]}{" "}
            <span className="font-normal text-muted-foreground tabular-nums">
              {formatSize(size)}
            </span>
          </button>
        ))}
        {trash > 0 && (
          <span
            aria-hidden="true"
            className="flex h-11 shrink-0 items-center gap-2 px-2.5 text-sm font-medium"
          >
            <span className="size-2.5 rounded-[3px] bg-muted-foreground/40" />
            Trash{" "}
            <span className="font-normal text-muted-foreground tabular-nums">
              {formatSize(trash)}
            </span>
          </span>
        )}
      </div>
    </div>
  );
}
