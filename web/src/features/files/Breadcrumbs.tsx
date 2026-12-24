import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { ChevronIcon } from "@/components/icons";

const LINK =
  "flex h-11 max-w-48 items-center rounded-lg outline-none hover:text-foreground hover:underline focus-visible:ring-[3px] focus-visible:ring-ring";

/** The way up from an opened folder. The folder itself is the page title right below. */
export function Breadcrumbs({ crumbs }: { crumbs: { id: string; name: string }[] }) {
  return (
    <nav aria-label="Breadcrumbs" className="-mt-2 -mb-5">
      <ol className="flex flex-wrap items-center text-muted-foreground">
        <Crumb>
          <Link to="/" className={LINK}>
            Files
          </Link>
        </Crumb>
        {crumbs.slice(0, -1).map(({ id, name }) => (
          <Crumb key={id}>
            <Link to="/folders/$folderId" params={{ folderId: id }} className={LINK} title={name}>
              <span className="truncate">{name}</span>
            </Link>
          </Crumb>
        ))}
      </ol>
    </nav>
  );
}

function Crumb({ children }: { children: ReactNode }) {
  return (
    <li className="flex min-w-0 items-center">
      {children}
      <ChevronIcon className="mx-1 size-4 -rotate-90" />
    </li>
  );
}
