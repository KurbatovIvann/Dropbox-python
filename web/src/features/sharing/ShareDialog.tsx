import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";

import { Loading, PULSE } from "@/components/page-states";
import { Button } from "@/components/ui/button";
import { Dialog, useCloseDialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ApiError, type FileItem } from "@/lib/api";
import { reasonOf } from "@/lib/api-error";
import { getAccessToken, sendVerificationCode } from "@/lib/auth";
import { formatDate, formatSize } from "@/lib/format";
import { meQuery } from "@/lib/me";

import { ConfirmEmail } from "./ConfirmEmail";
import { copyAddress, CopyButton } from "./CopyButton";
import {
  createLink,
  LINK_DAYS,
  linkAddress,
  linksQuery,
  turnOffLink,
  whyStopped,
  type LinkDays,
  type SharedLink,
} from "./queries";

interface ShareDialogProps {
  file: FileItem;
  onClose: () => void;
}

/** Makes a public link to a file, or shows the one it has. */
export function ShareDialog({ file, onClose }: ShareDialogProps) {
  const queryClient = useQueryClient();
  const me = useQuery(meQuery).data;
  const links = useQuery(linksQuery);
  const link = links.data?.find(({ node_id }) => node_id === file.id);
  const [days, setDays] = useState<LinkDays>(7);
  const [copied, setCopied] = useState(false);
  /** Waiting for the code; `error` is why it could not be sent. */
  const [confirming, setConfirming] = useState<{ error: Error | null } | null>(null);

  const create = async () => {
    const created = await createLink(file.id, days);
    setCopied(await copyAddress(created));
    setConfirming(null);
    queryClient.setQueryData(linksQuery.queryKey, (all) => [created, ...(all ?? [])]);
    void queryClient.invalidateQueries({ queryKey: linksQuery.queryKey });
  };

  const askForCode = async (email: string) => {
    try {
      await sendVerificationCode(email);
      setConfirming({ error: null });
    } catch (error) {
      setConfirming({ error: error as Error });
    }
  };

  const start = useMutation({
    mutationFn: async () => {
      const { email, email_verified } = me ?? (await queryClient.query(meQuery));
      if (!email_verified) {
        await askForCode(email);
        return;
      }
      try {
        await create();
      } catch (error) {
        if (!(error instanceof ApiError && error.code === "email_not_verified")) throw error;
        await askForCode(email);
      }
    },
  });

  return (
    <Dialog title={confirming ? "Confirm your email first" : "Share link"} onClose={onClose}>
      {confirming ? (
        <ConfirmEmail
          email={me?.email ?? "this address"}
          sendError={confirming.error}
          onConfirmed={async () => {
            // The token from before still says that the email is not confirmed.
            await getAccessToken({ forceRefresh: true });
            await queryClient.invalidateQueries({ queryKey: meQuery.queryKey });
            await create();
          }}
        />
      ) : (
        <>
          <p className="-mt-4 mb-5 truncate text-muted-foreground">
            {file.name}, {formatSize(file.size)}
          </p>
          {links.isPending ? (
            <Looking />
          ) : link ? (
            <Ready link={link} copied={copied} />
          ) : (
            <Choose
              days={days}
              onChange={setDays}
              error={start.error}
              pending={start.isPending}
              onCreate={() => {
                start.mutate();
              }}
            />
          )}
        </>
      )}
    </Dialog>
  );
}

/** Whether the file has a link already is not known yet. */
function Looking() {
  return (
    <>
      <Loading label="Looking for a link" name="share">
        <div className={`h-3 w-28 rounded-full bg-skeleton ${PULSE}`} />
        <div className={`mt-3.5 h-11 rounded-lg bg-skeleton ${PULSE}`} />
        <div className={`mt-6 h-3 w-4/5 rounded-full bg-skeleton ${PULSE}`} />
      </Loading>
      <div className="mt-8 flex justify-end">
        <Button variant="outline" data-testid="share-cancel" onClick={useCloseDialog()}>
          Cancel
        </Button>
      </div>
    </>
  );
}

interface ChooseProps {
  days: LinkDays;
  onChange: (days: LinkDays) => void;
  error: Error | null;
  pending: boolean;
  onCreate: () => void;
}

function Choose({ days, onChange, error, pending, onCreate }: ChooseProps) {
  return (
    <>
      <fieldset disabled={pending}>
        <legend className="mb-2 text-sm font-medium">Link works for</legend>
        <div className="grid grid-cols-3 gap-2">
          {LINK_DAYS.map((option) => (
            <label
              key={option}
              className="flex h-11 cursor-pointer items-center justify-center rounded-lg border font-medium hover:bg-accent has-checked:border-foreground has-checked:bg-selected has-focus-visible:ring-[3px] has-focus-visible:ring-ring"
            >
              <input
                type="radio"
                name="link-days"
                className="sr-only"
                data-testid={`link-days-${String(option)}`}
                checked={days === option}
                onChange={() => {
                  onChange(option);
                }}
              />
              {option === 1 ? "1 day" : `${String(option)} days`}
            </label>
          ))}
        </div>
      </fieldset>
      <p className="mt-4 text-sm text-muted-foreground">
        Anyone with the link can see and download this file until then.
      </p>
      {error && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {reasonOf(error)}
        </p>
      )}
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <Button variant="outline" data-testid="share-cancel" onClick={useCloseDialog()}>
          Cancel
        </Button>
        <Button data-testid="share-create" pending={pending} onClick={onCreate}>
          Create and copy link
        </Button>
      </div>
    </>
  );
}

function Ready({ link, copied }: { link: SharedLink; copied: boolean }) {
  const id = useId();
  const queryClient = useQueryClient();
  const off = useMutation({
    mutationFn: () => turnOffLink(link.id),
    onSuccess: () => {
      queryClient.setQueryData(linksQuery.queryKey, (all) =>
        all?.filter((other) => other.id !== link.id),
      );
    },
  });
  return (
    <>
      <label htmlFor={id} className="mb-2 block text-sm font-medium">
        Link
      </label>
      <div className="flex gap-2">
        <Input
          id={id}
          readOnly
          className="h-11 bg-secondary"
          data-testid="share-address"
          value={linkAddress(link)}
          onFocus={(event) => {
            event.target.select();
          }}
        />
        <CopyButton link={link} copiedAtFirst={copied} />
      </div>
      <p className="mt-4 text-sm text-muted-foreground">
        {whyStopped(link)?.long ??
          `Anyone with the link can see and download this file until ${formatDate(link.expires_at)}.`}
      </p>
      {off.isError && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {reasonOf(off.error)}
        </p>
      )}
      <div className="mt-6 flex flex-wrap justify-between gap-2 border-t pt-4">
        <Button
          variant="ghost"
          className="-ml-4 text-destructive"
          data-testid="share-off"
          pending={off.isPending}
          onClick={() => {
            off.mutate();
          }}
        >
          Turn off link
        </Button>
        <Button variant="outline" data-testid="share-done" onClick={useCloseDialog()}>
          Done
        </Button>
      </div>
    </>
  );
}
