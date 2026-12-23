import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { FilesIcon, LogoMark, SignOutIcon } from "@/components/icons";
import { ThemeSelect } from "@/components/ThemeSelect";
import { Button } from "@/components/ui/button";

interface AppShellProps {
  email: string;
  onSignOut: () => void;
  /** The main action. On a phone it floats above the page, within reach of the thumb. */
  action: ReactNode;
  children: ReactNode;
}

/** Everything around a signed-in page: a sidebar on a wide screen, a top bar on a phone. */
export function AppShell({ email, onSignOut, action, children }: AppShellProps) {
  return (
    <div className="min-h-dvh md:grid md:grid-cols-[17rem_minmax(0,1fr)]">
      <header className="flex items-center gap-1 bg-sidebar px-4 py-2 md:sticky md:top-0 md:h-dvh md:flex-col md:items-stretch md:gap-6 md:px-4 md:py-5">
        <Link
          to="/"
          className="flex h-11 items-center gap-2.5 rounded-lg font-display text-xl font-bold tracking-tight outline-none focus-visible:ring-[3px] focus-visible:ring-ring md:px-2"
        >
          <LogoMark />
          Komora
        </Link>
        <div className="max-md:fixed max-md:right-4 max-md:bottom-5 max-md:z-10 md:contents">
          {action}
        </div>
        {/* On a phone, Files is the only destination for now and the logo leads there. */}
        <nav aria-label="Library" className="hidden md:block">
          <Link
            to="/"
            activeOptions={{ exact: true }}
            className="flex h-11 items-center gap-3 rounded-lg px-3 font-medium outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring aria-[current=page]:bg-selected aria-[current=page]:font-semibold"
          >
            <FilesIcon />
            Files
          </Link>
        </nav>
        <div className="ml-auto flex items-center gap-1 md:mt-auto md:ml-0 md:flex-col md:items-stretch">
          <ThemeSelect />
          <div className="flex items-center gap-1 md:gap-3 md:pl-2">
            <span
              aria-hidden="true"
              className="hidden size-9 shrink-0 items-center justify-center rounded-full bg-avatar text-sm font-semibold text-white uppercase md:flex"
            >
              {email.charAt(0)}
            </span>
            <span
              className="min-w-0 flex-1 truncate text-sm font-medium max-md:sr-only"
              title={email}
              data-testid="header-email"
            >
              {email}
            </span>
            <Button
              variant="ghost"
              size="icon"
              aria-label="Sign out"
              title="Sign out"
              onClick={onSignOut}
              data-testid="sign-out-button"
            >
              <SignOutIcon />
            </Button>
          </div>
        </div>
      </header>
      {children}
    </div>
  );
}
