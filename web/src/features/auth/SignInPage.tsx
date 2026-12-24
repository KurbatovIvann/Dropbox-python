import { Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { AuthClientError, sendVerificationCode, signIn } from "@/lib/auth";

import { AuthScreen } from "./AuthScreen";
import { FormField } from "./FormField";
import { errorMessage } from "@/lib/auth-messages";
import { finishSignIn } from "./session";
import { field, secret, useSubmit } from "./use-submit";
import { VerifyEmailStep, type Credentials } from "./VerifyEmailStep";

/** Neon Auth refuses the password, or our API refuses the JWT, until the email is verified. */
function isEmailNotVerified(error: unknown): boolean {
  if (error instanceof AuthClientError) return error.code === "email_not_verified";
  return (
    error instanceof ApiError &&
    error.status === 403 &&
    /verify your email/i.test(error.detail ?? "")
  );
}

interface Unverified {
  account: Credentials;
  sendError: string | null;
}

export function SignInPage() {
  const navigate = useNavigate();
  // An account whose sign-up was never finished: ask for an email code instead of failing.
  const [unverified, setUnverified] = useState<Unverified | null>(null);

  const { pending, error, onSubmit } = useSubmit(async (form) => {
    const account = {
      email: field(form, "sign-in-email"),
      password: secret(form, "sign-in-password"),
    };
    try {
      await signIn(account.email, account.password);
      await finishSignIn();
    } catch (caught) {
      if (!isEmailNotVerified(caught)) throw caught;
      let sendError: string | null = null;
      try {
        await sendVerificationCode(account.email);
      } catch (sendFailure) {
        // Still show the code step: an earlier code may work, and "Send a new code" is there.
        sendError = errorMessage(sendFailure);
      }
      setUnverified({ account, sendError });
      return;
    }
    await navigate({ to: "/" });
  });

  const footer = (
    <>
      No account yet?{" "}
      <Link
        to="/sign-up"
        className="-my-3 inline-block py-3 font-semibold text-foreground underline"
      >
        Sign up
      </Link>
    </>
  );

  if (unverified) {
    return (
      <VerifyEmailStep
        account={unverified.account}
        idPrefix="sign-in"
        description={`Your email is not verified yet. Enter the code we emailed to ${unverified.account.email} to sign in.`}
        footer={footer}
        sendError={unverified.sendError}
      />
    );
  }

  return (
    <AuthScreen title="Sign in" description="Welcome back to your files." footer={footer}>
      <form className="grid gap-5" onSubmit={onSubmit} aria-label="Sign in">
        <FormField
          id="sign-in-email"
          label="Email"
          type="email"
          autoComplete="username"
          readOnly={pending}
        />
        <FormField
          id="sign-in-password"
          label="Password"
          type="password"
          autoComplete="current-password"
          readOnly={pending}
        />
        {error && <Alert data-testid="sign-in-error">{error}</Alert>}
        <Button type="submit" size="lg" pending={pending} data-testid="sign-in-submit">
          {pending ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </AuthScreen>
  );
}
