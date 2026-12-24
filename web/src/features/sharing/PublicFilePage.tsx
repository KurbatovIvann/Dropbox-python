import { useMutation, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useState } from "react";

import { FileIcon } from "@/components/FileIcon";
import { DownloadIcon, LinkIcon, LogoMark } from "@/components/icons";
import { Centered, LoadFailed, PULSE } from "@/components/page-states";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import { ApiError } from "@/lib/api";
import { reasonOf } from "@/lib/api-error";
import { fileKind, KIND_NAMES, previewKind } from "@/lib/file-kind";
import { formatDate, formatSize } from "@/lib/format";
import { useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";

import {
  downloadPublicFile,
  publicFileQuery,
  publicPreviewQuery,
  type PublicFile,
} from "./queries";
import { ReportDialog } from "./ReportDialog";

/** `/s/<token>`: one shared file, for anyone who has the link. */
export function PublicFilePage({ token }: { token: string }) {
  // There is no theme switch here, but the page still follows the device.
  useTheme();
  const file = useQuery(publicFileQuery(token));
  const isGone = file.error instanceof ApiError && file.error.status === 404;
  return (
    <div className="flex min-h-dvh flex-col bg-sidebar">
      <title>{file.data && !isGone ? `${file.data.name} · Komora` : "Shared file · Komora"}</title>
      {/* The address is the key to the file: keep it out of search and of other sites' logs. */}
      <meta name="robots" content="noindex, nofollow" />
      <meta name="referrer" content="no-referrer" />
      <header className="flex items-center justify-between gap-2 px-4 py-4 sm:px-5 md:px-10">
        <span className="flex items-center gap-2.5 font-display text-xl font-bold tracking-tight">
          <LogoMark />
          Komora
        </span>
        <Button variant="outline" className="max-sm:px-3 max-sm:text-sm" asChild>
          <Link to="/sign-up" data-testid="public-sign-up">
            Get your own space
          </Link>
        </Button>
      </header>
      <main className="flex flex-1 flex-col px-5 pb-14 md:px-10">
        {file.isPending && (
          <div role="status" aria-label="Loading the file" className="m-auto animate-appear">
            <Spinner className="size-9" />
          </div>
        )}
        {isGone && <Gone />}
        {/* Asked again when the visitor comes back: a failure then leaves the file on screen. */}
        {file.isLoadingError && !isGone && (
          <LoadFailed
            title="Could not open this link."
            name="public"
            error={file.error}
            retrying={file.isFetching}
            onRetry={() => void file.refetch()}
          />
        )}
        {file.data && !isGone && <Shown token={token} file={file.data} />}
      </main>
    </div>
  );
}

/** One text for every reason, as the server gives one answer for all of them. */
function Gone() {
  return (
    <Centered>
      <span className="mb-2 flex size-18 items-center justify-center rounded-[1.25rem] bg-secondary text-muted-foreground">
        <LinkIcon className="size-9" />
      </span>
      <h1 className="font-display text-2xl font-semibold tracking-tight">
        This link no longer works
      </h1>
      <p className="max-w-sm text-muted-foreground">
        It expired or its owner turned it off. Ask them for a new one.
      </p>
    </Centered>
  );
}

function Shown({ token, file }: { token: string; file: PublicFile }) {
  const kind = fileKind(file.name, file.content_type);
  const [isReporting, setIsReporting] = useState(false);
  const download = useMutation({ mutationFn: () => downloadPublicFile(token) });
  return (
    <div className="m-auto flex w-full max-w-6xl items-center gap-x-14 gap-y-8 max-lg:flex-col">
      <Picture token={token} file={file} />
      <div className="flex w-full max-w-md flex-col gap-4 lg:w-80 lg:shrink-0">
        <h1 className="font-display text-3xl font-semibold tracking-tight wrap-anywhere">
          {file.name}
        </h1>
        <p className="text-muted-foreground">
          {KIND_NAMES[kind]}, {formatSize(file.size)}
          <br />
          This link works until{" "}
          <time dateTime={file.expires_at}>{formatDate(file.expires_at)}</time>.
        </p>
        <Button
          className="h-12.5"
          data-testid="public-download"
          pending={download.isPending}
          onClick={() => {
            download.mutate();
          }}
        >
          <DownloadIcon />
          Download
        </Button>
        {download.isError && (
          <p role="alert" className="text-sm text-destructive">
            {reasonOf(download.error)}
          </p>
        )}
        <Button
          variant="ghost"
          className="-ml-4 self-start text-muted-foreground"
          data-testid="public-report"
          onClick={() => {
            setIsReporting(true);
          }}
        >
          Report this file
        </Button>
      </div>
      {isReporting && (
        <ReportDialog
          token={token}
          onClose={() => {
            setIsReporting(false);
          }}
        />
      )}
    </div>
  );
}

/** The picture, or the icon of the kind for everything else and until the picture is there. */
function Picture({ token, file }: { token: string; file: PublicFile }) {
  const isPicture = previewKind(file.name, file.content_type) === "image";
  const { data: url, isLoading } = useQuery({
    ...publicPreviewQuery(token),
    enabled: isPicture,
  });
  const [isBroken, setIsBroken] = useState(false);
  if (url && !isBroken) {
    return (
      <img
        src={url}
        alt={file.name}
        referrerPolicy="no-referrer"
        data-testid="public-picture"
        className="max-h-[45dvh] min-w-0 rounded-xl object-contain lg:max-h-[75dvh] lg:flex-1"
        onError={() => {
          setIsBroken(true);
        }}
      />
    );
  }
  return (
    <div
      className={cn(
        "flex h-56 w-full max-w-md items-center justify-center rounded-xl bg-secondary lg:h-100 lg:max-w-none lg:flex-1",
        isLoading && PULSE,
      )}
    >
      <FileIcon kind={fileKind(file.name, file.content_type)} className="size-24" />
    </div>
  );
}
