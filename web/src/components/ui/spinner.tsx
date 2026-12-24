import { cn } from "@/lib/utils";

/** Turns while something is on its way. Whatever it is in says what. */
export function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        // Slow instead of still: without any movement it would look like a letter C.
        "block size-5 animate-spin rounded-full border-3 border-current/25 border-t-current motion-reduce:[animation-duration:3s]",
        className,
      )}
    />
  );
}
