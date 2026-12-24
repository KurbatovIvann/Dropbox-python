import { useNavigate } from "@tanstack/react-router";
import { useState, type ReactNode } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { refreshSession, sendVerificationCode, signIn, verifyEmail } from "@/lib/auth";

import { AuthScreen } from "./AuthScreen";
import { FormField } from "./FormField";
import { errorMessage } from "@/lib/auth-messages";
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
  const [resendPending, setResendPending] = useState(false);
  const [resendError, setResendError] = useState<string | null>(sendError);
  const [codeSent, setCodeSent] = useState(false);

  const verification = useSubmit(async (form) => {
    setResendError(null);
    setCodeSent(false);
    await verifyEmail(account.email, field(form, `${idPrefix}-code`));
    // Neon Auth signs in after verification by default; if it did not, sign in ourselves.
    if (!(await refreshSession())) await signIn(account.email, account.password);
    await finishSignIn();
    await navigate({ to: "/" });
  });

  async function resend(): Promise<void> {
    if (resendPending) return;
    setResendPending(true);
    setResendError(null);
    setCodeSent(false);
    verification.clearError();
    try {
      await sendVerificationCode(account.email);
      setCodeSent(true);
    } catch (caught) {
      setResendError(errorMessage(caught));
    } finally {
      setResendPending(false);
    }
  }

  const error = verification.error ?? resendError;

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
        {codeSent && (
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
          pending={resendPending}
          onClick={() => void resend()}
          data-testid="resend-code"
        >
          {resendPending ? "Sending…" : "Send a new code"}
        </Button>
      </form>
    </AuthScreen>
  );
}
