import { useQueryClient } from "@tanstack/react-query";
import { Link, useRouter } from "@tanstack/react-router";

import { Page } from "@/components/Page";
import { Centered } from "@/components/page-states";
import { Button } from "@/components/ui/button";

/** In place of a page that threw while rendering. Failed requests have their own messages. */
export function PageFailed() {
  const router = useRouter();
  const queryClient = useQueryClient();
  return (
    <Page title="Something went wrong">
      <Centered>
        <p role="alert" className="max-w-sm text-muted-foreground">
          This page could not be shown. Your files are safe.
        </p>
        <Button
          className="mt-2"
          data-testid="page-retry"
          onClick={() => {
            // What is loaded may be what broke the page.
            void queryClient.resetQueries();
            void router.invalidate();
          }}
        >
          Try again
        </Button>
      </Centered>
    </Page>
  );
}

export function PageNotFound() {
  return (
    <Page title="Page not found">
      <Centered>
        <p className="max-w-sm text-muted-foreground">There is nothing at this address.</p>
        <Button asChild className="mt-2">
          <Link to="/">Go to Files</Link>
        </Button>
      </Centered>
    </Page>
  );
}
