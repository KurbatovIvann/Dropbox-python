import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

// shadcn/ui Alert (new-york style, destructive variant only for now). Owned code.
function Alert({ className, ...props }: ComponentProps<"div">) {
  return (
    <div
      data-slot="alert"
      role="alert"
      className={cn(
        "w-full rounded-lg border border-destructive/50 px-4 py-3 text-sm text-destructive",
        className,
      )}
      {...props}
    />
  );
}

export { Alert };
