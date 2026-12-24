import { useMutation } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useRef, useState, type ReactNode } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { refreshSession, sendVerificationCode, signIn, verifyEmail } from "@/lib/auth";
import { errorMessage } from "@/lib/auth-messages";

import { AuthScreen } from "./AuthScreen";
import { FormField } from "./FormField";
import { finishSignIn } from "./session";
import { field, useSubmit } from "./use-submit";

export interface Credentials {
  email: string;
  password: string;
}

interface VerifyEmailStepProps {
  /** Kept in memory only, to sign in if verification does not. */
  account: Credentials;
  /** Prefix of the test ids, so each page keeps its own (`sign-up-code`, `sign-in-code`, …). */
  idPrefix: "sign-up" | "sign-in";
  description: string;
  footer: ReactNode;
  /** Why the first code could not be sent, if it could not. */
  sendError?: string | null;
}

/** The email-code step shared by sign-up and by signing in to an account that is not verified. */
export function VerifyEmailStep({
  account,
  idPrefix,
  description,
  footer,
  sendError = null,
}: VerifyEmailStepProps) {
  const navigate = useNavigate();
  const [isFirst, setIsFirst] = useState(true);
  /** A code works once: if only the next step failed, trying again must not send it again. */
  const isVerified = useRef(false);

  const resend = useMutation({ mutationFn: () => sendVerificationCode(account.email) });
  const verification = useSubmit(async (form) => {
    setIsFirst(false);
    resend.reset();
    if (!isVerified.current) await verifyEmail(account.email, field(form, `${idPrefix}-code`));
    isVerified.current = true;
    // Neon Auth signs in after verification by default; if it did not, sign in ourselves.
    if (!(await refreshSession())) await signIn(account.email, account.password);
    await finishSignIn();
    await navigate({ to: "/" });
  });

  const error =
    verification.error ??
    (resend.error && errorMessage(resend.error)) ??
    (isFirst ? sendError : null);

  return (
    <AuthScreen title="Check your email" description={description} footer={footer}>
      {/* `key` gives this step fresh inputs: React would otherwise reuse the email field. */}
      <form
        key="verify"
        className="grid gap-5"
        onSubmit={verification.onSubmit}
        aria-label="Verify email"
      >
        <FormField
          id={`${idPrefix}-code`}
          label="Email code"
          inputMode="numeric"
          autoComplete="one-time-code"
          readOnly={verification.pending}
        />
        {error && <Alert data-testid={`${idPrefix}-error`}>{error}</Alert>}
        {resend.isSuccess && (
          <p role="status" className="text-sm text-muted-foreground" data-testid="code-sent">
            We sent a new code to {account.email}.
          </p>
        )}
        <Button
          type="submit"
          size="lg"
          pending={verification.pending}
          data-testid={`${idPrefix}-verify`}
        >
          {verification.pending ? "Checking…" : "Verify and sign in"}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="lg"
          pending={resend.isPending}
          onClick={() => {
            setIsFirst(false);
            verification.clearError();
            resend.mutate();
          }}
          data-testid="resend-code"
        >
          {resend.isPending ? "Sending…" : "Send a new code"}
        </Button>
      </form>
    </AuthScreen>
  );
}
