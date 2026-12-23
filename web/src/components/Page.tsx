import type { ReactNode } from "react";

interface PageProps {
  title: string;
  /** A short line next to the title, e.g. how many files there are. */
  note?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}

/** A signed-in page. On a phone the room at the end keeps the last row clear of the tab bar. */
export function Page({ title, note, actions, children }: PageProps) {
  return (
    <main className="flex min-w-0 flex-1 flex-col gap-6 px-5 pt-5 pb-40 md:px-10 md:pt-6 md:pb-8">
      <div className="flex items-center justify-between gap-4">
        <div className="flex min-w-0 gap-x-4 max-md:flex-col md:items-baseline">
          <h1 className="font-display text-4xl font-semibold tracking-tight">{title}</h1>
          {note}
        </div>
        <div className="flex items-center gap-2">{actions}</div>
      </div>
      {children}
    </main>
  );
}
