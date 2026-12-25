import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import {
  createRootRouteWithContext,
  Outlet,
  redirect,
  useLocation,
  useMatch,
  useMatches,
  useNavigate,
  useRouter,
} from "@tanstack/react-router";
import { useCallback, useEffect, useMemo } from "react";

import { AppShell } from "@/components/AppShell";
import { NoticeProvider } from "@/components/Notice";
import { addUploadedFile, useBreadcrumbs, useIsMissingFolder } from "@/features/files/queries";
import { searchQueryKey, searchText } from "@/features/search/queries";
import { SearchBox } from "@/features/search/SearchBox";
import { DropArea } from "@/features/upload/DropArea";
import { UploadProvider } from "@/features/upload/upload-context";
import { UploadTray } from "@/features/upload/UploadTray";
import { useUploads } from "@/features/upload/use-uploads";
import type { FileItem } from "@/lib/api";
import { refreshSpace } from "@/lib/me";
import { ensureSession, signOut, useAuthState } from "@/lib/auth";

export interface RouterContext {
  queryClient: QueryClient;
}

/** Pages for signed-out visitors; every other page needs a session. */
const PUBLIC_PATHS = new Set(["/sign-in", "/sign-up"]);

/** A shared file is for anyone: with or without an account it looks the same. */
const isSharedFile = (pathname: string) => pathname.startsWith("/s/");

export const Route = createRootRouteWithContext<RouterContext>()({
  beforeLoad: async ({ location }) => {
    if (isSharedFile(location.pathname)) return;
    const user = await ensureSession();
    const isPublic = PUBLIC_PATHS.has(location.pathname);
    if (!user && !isPublic) redirect({ to: "/sign-in", throw: true });
    if (user && isPublic) redirect({ to: "/", throw: true });
  },
  component: RootLayout,
});

function RootLayout() {
  const auth = useAuthState();
  const { pathname } = useLocation();
  // The location is already the next page while that one loads; this is the page on the screen.
  const isShownPublic = useMatches({
    select: (matches) => PUBLIC_PATHS.has(matches.at(-1)?.pathname ?? ""),
  });
  const navigate = useNavigate();
  const isPublic = PUBLIC_PATHS.has(pathname) || isSharedFile(pathname);

  // Sign-out (button, or a second 401 from the API) sends the user back to the sign-in page.
  useEffect(() => {
    if (auth.status === "signed-out" && !isPublic) void navigate({ to: "/sign-in" });
  }, [auth.status, isPublic, navigate]);

  if (auth.status === "signed-in" && !isPublic) {
    return <SignedInLayout key={auth.user.id} email={auth.user.email} />;
  }
  // On the way to the sign-in page. Without a session the old page would only ask for data in vain.
  if (auth.status === "signed-out" && !isShownPublic) return null;
  return <Outlet />;
}

/** Holds the uploads, so they go on while the person moves between pages. */
function SignedInLayout({ email }: { email: string }) {
  const queryClient = useQueryClient();
  const folderId =
    useMatch({ from: "/folders/$folderId", shouldThrow: false })?.params.folderId ?? null;
  const breadcrumbs = useBreadcrumbs(folderId);
  const isMissing = useIsMissingFolder(folderId);
  const onUploaded = useCallback(
    (file: FileItem) => {
      void addUploadedFile(queryClient, file);
      void queryClient.invalidateQueries({ queryKey: searchQueryKey });
      void refreshSpace(queryClient);
    },
    [queryClient],
  );
  // A page that is not a folder has no place of its own for files: they go to the top level.
  const folderName = folderId === null ? "Files" : (breadcrumbs?.at(-1)?.name ?? null);
  const to = useMemo(() => ({ id: folderId, name: folderName }), [folderId, folderName]);
  const uploads = useUploads(onUploaded, to);

  return (
    <NoticeProvider>
      <AppShell email={email} onSignOut={signOut} search={<Search />}>
        <UploadProvider uploads={uploads} to={to}>
          <Outlet />
        </UploadProvider>
        <UploadTray uploads={uploads} />
        <DropArea uploads={uploads} folderName={folderName} isMissing={isMissing} />
      </AppShell>
    </NoticeProvider>
  );
}

/** The search lives in the address, so Back and a reload keep it. */
function Search() {
  // The location changes at once, a match only when its page has loaded.
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const { history } = useRouter();
  const isOpen = pathname === "/search";
  const onSearch = useCallback(
    (q: string) => {
      // The first search is a new page to come back from; refining it is not. So clearing the box
      // goes back to where the search began.
      if (q) void navigate({ to: "/search", search: { q }, replace: isOpen });
      else if (history.canGoBack()) history.back();
      else void navigate({ to: "/", replace: true });
    },
    [navigate, history, isOpen],
  );
  return <SearchBox text={isOpen ? searchText(search) : ""} page={pathname} onSearch={onSearch} />;
}
