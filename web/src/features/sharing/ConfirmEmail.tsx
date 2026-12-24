import { useMutation } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api";
import { reasonOf } from "@/lib/api-error";
import { sendVerificationCode, verifyEmail } from "@/lib/auth";
import { errorMessage } from "@/lib/auth-messages";

interface ConfirmEmailProps {
  email: string;
  /** Why the first code could not be sent, if it could not. */
  sendError: Error | null;
  /** What to do next. It failing shows here too. */
  onConfirmed: () => Promise<unknown>;
}

/** Asks for the code from the email, once per account, before its first public link. */
export function ConfirmEmail({ email, sendError, onConfirmed }: ConfirmEmailProps) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [code, setCode] = useState("");
  const [isFirst, setIsFirst] = useState(true);
  /** A code works once: if only the next step failed, trying again must not send it again. */
  const isVerified = useRef(false);
  const confirm = useMutation({
    mutationFn: async () => {
      if (!isVerified.current) await verifyEmail(email, code.trim());
      isVerified.current = true;
      await onConfirmed();
    },
  });
  const resend = useMutation({ mutationFn: () => sendVerificationCode(email) });

  useEffect(() => {
    input.current?.focus();
  }, []);

  const error = confirm.error ?? resend.error ?? (isFirst ? sendError : null);
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!confirm.isPending) confirm.mutate();
      }}
    >
      <p className="mb-5 wrap-anywhere">
        Public links can be opened by anyone, so we check once that you own {email}.
        {!(isFirst && sendError) && " We sent a 6-digit code there."}
      </p>
      <Label htmlFor={id} className="mb-2">
        Code from the email
      </Label>
      <Input
        id={id}
        ref={input}
        data-testid="share-code"
        inputMode="numeric"
        autoComplete="one-time-code"
        required
        readOnly={confirm.isPending}
        value={code}
        aria-invalid={confirm.isError}
        aria-describedby={error ? `${id}-error` : undefined}
        onChange={(event) => {
          setCode(event.target.value);
          confirm.reset();
        }}
      />
      {error && (
        <p id={`${id}-error`} role="alert" className="mt-2 text-sm text-destructive">
          {error instanceof ApiError ? reasonOf(error) : errorMessage(error)}
        </p>
      )}
      {resend.isSuccess && !error && (
        <p role="status" className="mt-2 text-sm text-muted-foreground">
          We sent a new code.
        </p>
      )}
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <Button
          type="button"
          variant="ghost"
          data-testid="share-resend"
          pending={resend.isPending}
          onClick={() => {
            setIsFirst(false);
            confirm.reset();
            resend.mutate();
          }}
        >
          Send a new code
        </Button>
        <Button type="submit" data-testid="share-confirm" pending={confirm.isPending}>
          Confirm and share
        </Button>
      </div>
    </form>
  );
}
