import type { FileItem } from "@/lib/api";
import { FILE_KINDS, fileKind, type FileKind } from "@/lib/file-kind";

export interface KindGroup {
  kind: FileKind;
  count: number;
  size: number;
  /** Sizes of the slices, biggest first. The smallest files share the last one. */
  slices: number[];
}

export const sizeOf = (files: FileItem[]) => files.reduce((sum, file) => sum + file.size, 0);

/** Below this share of the whole a slice would be thinner than about 3 px. */
const MIN_SHARE = 1 / 300;

/**
 * The files grouped by kind, in a fixed order, without the kinds that have none. `whole` is what
 * the full width of the strip stands for: the files alone, or all the space of the account.
 */
export function groupByKind(files: FileItem[], whole = sizeOf(files)): KindGroup[] {
  return FILE_KINDS.flatMap((kind) => {
    const sizes = files
      .filter((file) => fileKind(file.name, file.content_type) === kind)
      .map((file) => file.size);
    if (sizes.length === 0) return [];

    const size = sizes.reduce((sum, each) => sum + each, 0);
    const slices = sizes.filter((each) => each >= whole * MIN_SHARE).sort((a, b) => b - a);
    const rest = size - slices.reduce((sum, each) => sum + each, 0);
    if (rest > 0) slices.push(rest);
    return [{ kind, count: sizes.length, size, slices }];
  });
}
