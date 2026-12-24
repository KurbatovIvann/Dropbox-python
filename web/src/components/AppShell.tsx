import { Link, useLocation } from "@tanstack/react-router";
import { useState, type ReactNode } from "react";

import {
  FilesIcon,
  LinkIcon,
  LogoMark,
  RecentIcon,
  SignOutIcon,
  TrashIcon,
} from "@/components/icons";
import { ProgressLine } from "@/components/ProgressLine";
import { ThemeSelect } from "@/components/ThemeSelect";
import { Button } from "@/components/ui/button";

interface AppShellProps {
  email: string;
  /** Settles when the person is signed out. */
  onSignOut: () => Promise<void>;
  /** Above every page. */
  search: ReactNode;
  children: ReactNode;
}

const DESTINATIONS = [
  { to: "/", label: "Files", Icon: FilesIcon },
  { to: "/recent", label: "Recent", Icon: RecentIcon },
  // The tab bar of a phone has room for one word only.
  { to: "/links", label: "Shared links", short: "Links", Icon: LinkIcon },
  { to: "/trash", label: "Trash", Icon: TrashIcon },
] as const;

/** Everything around a signed-in page: a sidebar on a wide screen, a top bar on a phone. */
export function AppShell({ email, onSignOut, search, children }: AppShellProps) {
  const [isLeaving, setIsLeaving] = useState(false);
  const isInFolder = useLocation().pathname.startsWith("/folders/");
  return (
    <div className="min-h-dvh md:grid md:grid-cols-[17rem_minmax(0,1fr)]">
      <ProgressLine />
      <header className="flex items-center gap-1 bg-sidebar px-4 py-2 md:sticky md:top-0 md:h-dvh md:flex-col md:items-stretch md:gap-6 md:px-4 md:py-5">
        <Link
          to="/"
          className="flex h-11 items-center gap-2.5 rounded-lg font-display text-xl font-bold tracking-tight outline-none focus-visible:ring-[3px] focus-visible:ring-ring md:px-2"
        >
          <LogoMark />
          Komora
        </Link>
        {/* On a phone, a tab bar at the bottom of the screen. */}
        <nav
          aria-label="Library"
          className="max-md:fixed max-md:inset-x-0 max-md:bottom-0 max-md:z-10 max-md:flex max-md:border-t max-md:bg-background md:space-y-0.5"
        >
          {DESTINATIONS.map(({ to, label, Icon, ...rest }) => (
            <Link
              key={to}
              to={to}
              activeOptions={{ exact: true }}
              // A folder is a part of Files, though not that page itself.
              inactiveProps={{ "aria-current": to === "/" && isInFolder ? "true" : undefined }}
              className="flex items-center font-medium outline-none focus-visible:ring-[3px] focus-visible:ring-ring aria-[current]:font-semibold max-md:h-15 max-md:flex-1 max-md:flex-col max-md:justify-center max-md:gap-0.5 max-md:text-[0.8125rem] max-md:text-muted-foreground max-md:focus-visible:ring-inset max-md:aria-[current]:text-foreground md:h-11 md:gap-3 md:rounded-lg md:px-3 md:hover:bg-accent md:aria-[current]:bg-selected"
            >
              <Icon />
              {"short" in rest ? (
                <>
                  <span className="max-md:sr-only">{label}</span>
                  <span aria-hidden="true" className="md:hidden">
                    {rest.short}
                  </span>
                </>
              ) : (
                label
              )}
            </Link>
          ))}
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
              pending={isLeaving}
              onClick={() => {
                setIsLeaving(true);
                void onSignOut();
              }}
              data-testid="sign-out-button"
            >
              <SignOutIcon />
            </Button>
          </div>
        </div>
      </header>
      <div className="flex min-h-[calc(100dvh-3.75rem)] min-w-0 flex-col md:min-h-dvh">
        <div className="px-5 pt-4 md:px-10 md:pt-6">{search}</div>
        {children}
      </div>
    </div>
  );
}
