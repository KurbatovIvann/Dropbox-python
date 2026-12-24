import type { ReactNode } from "react";

import { PULSE } from "./page-states";

interface PageProps {
  title: string;
  /** The real title is still on its way; `title` is what a screen reader says until then. */
  isTitlePending?: boolean;
  /** A short line next to the title, e.g. how many files there are. */
  note?: ReactNode;
  actions?: ReactNode;
  /** Above the title, e.g. the way up from a folder. */
  above?: ReactNode;
  children: ReactNode;
}

/** A signed-in page. On a phone the room at the end keeps the last row clear of the tab bar. */
export function Page({ title, isTitlePending = false, note, actions, above, children }: PageProps) {
  return (
    <main className="flex min-w-0 flex-1 flex-col gap-6 px-5 pt-5 pb-40 md:px-10 md:pt-6 md:pb-8">
      {above}
      {/* A long title takes a line of its own and the actions go under it. */}
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
        <div className="flex min-w-0 gap-x-4 max-xl:flex-col xl:items-baseline">
          <h1
            title={isTitlePending ? undefined : title}
            tabIndex={-1}
            className="line-clamp-2 min-w-0 pb-1 font-display text-4xl font-semibold tracking-tight wrap-anywhere outline-none"
          >
            {isTitlePending ? (
              <>
                <span className="sr-only">{title}</span>
                <span
                  className={`my-1.5 block h-8 w-48 max-w-full rounded-lg bg-skeleton ${PULSE}`}
                />
              </>
            ) : (
              title
            )}
          </h1>
          {note && <div className="min-w-0 xl:shrink-0">{note}</div>}
        </div>
        <div className="flex shrink-0 items-center gap-2">{actions}</div>
      </div>
      {children}
    </main>
  );
}
