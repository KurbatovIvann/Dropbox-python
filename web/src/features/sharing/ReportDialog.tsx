import { useMutation } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, useCloseDialog } from "@/components/ui/dialog";
import { reasonOf } from "@/lib/api-error";

import { REPORT_REASONS, reportFile, type ReportReason } from "./queries";

interface ReportDialogProps {
  token: string;
  onClose: () => void;
}

/** Tells us that a shared file should not be there. */
export function ReportDialog({ token, onClose }: ReportDialogProps) {
  const report = useMutation({ mutationFn: (reason: ReportReason) => reportFile(token, reason) });
  return (
    <Dialog title={report.isSuccess ? "Thank you" : "Report this file"} onClose={onClose}>
      {report.isSuccess ? (
        <Thanks />
      ) : (
        <Reasons
          error={report.error}
          sending={report.isPending}
          onSend={(reason) => {
            report.mutate(reason);
          }}
        />
      )}
    </Dialog>
  );
}

interface ReasonsProps {
  error: Error | null;
  sending: boolean;
  onSend: (reason: ReportReason) => void;
}

function Reasons({ error, sending, onSend }: ReasonsProps) {
  const [reason, setReason] = useState<ReportReason | null>(null);
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (reason && !sending) onSend(reason);
      }}
    >
      <fieldset disabled={sending}>
        <legend className="mb-2 text-muted-foreground">What is wrong with it?</legend>
        {(Object.keys(REPORT_REASONS) as ReportReason[]).map((option) => (
          <label key={option} className="flex min-h-11 cursor-pointer items-center gap-3 py-2">
            <input
              type="radio"
              name="report-reason"
              required
              className="size-5 shrink-0 accent-primary"
              data-testid={`report-${option}`}
              checked={reason === option}
              onChange={() => {
                setReason(option);
              }}
            />
            {REPORT_REASONS[option]}
          </label>
        ))}
      </fieldset>
      {error && (
        <p role="alert" className="mt-3 text-sm text-destructive">
          {reasonOf(error)}
        </p>
      )}
      <div className="mt-6 flex justify-end gap-2">
        <Button type="button" variant="outline" onClick={useCloseDialog()}>
          Cancel
        </Button>
        <Button type="submit" data-testid="report-send" pending={sending}>
          Send report
        </Button>
      </div>
    </form>
  );
}

function Thanks() {
  const close = useRef<HTMLButtonElement>(null);
  // The button that had the focus is gone.
  useEffect(() => {
    close.current?.focus();
  }, []);
  return (
    <>
      <p role="status" className="text-muted-foreground">
        We got your report. If more people report this file, its link stops working.
      </p>
      <div className="mt-6 flex justify-end">
        <Button ref={close} data-testid="report-close" onClick={useCloseDialog()}>
          Close
        </Button>
      </div>
    </>
  );
}
