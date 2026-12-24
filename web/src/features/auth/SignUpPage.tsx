import { Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { signUp } from "@/lib/auth";

import { AuthScreen } from "./AuthScreen";
import { FormField } from "./FormField";
import { finishSignIn } from "./session";
import { field, secret, useSubmit } from "./use-submit";
import { VerifyEmailStep, type Credentials } from "./VerifyEmailStep";

export function SignUpPage() {
  const navigate = useNavigate();
  // Kept in memory only between the two steps, to sign in if verification does not.
  const [pendingAccount, setPendingAccount] = useState<Credentials | null>(null);

  async function enterApp(): Promise<void> {
    await finishSignIn();
    await navigate({ to: "/" });
  }

  const credentials = useSubmit(async (form) => {
    const account = {
      email: field(form, "sign-up-email"),
      password: secret(form, "sign-up-password"),
    };
    const { verificationRequired } = await signUp(account.email, account.password);
    if (verificationRequired) {
      setPendingAccount(account);
      return;
    }
    await enterApp();
  });

  const footer = (
    <>
      Already have an account?{" "}
      <Link
        to="/sign-in"
        className="-my-3 inline-block py-3 font-semibold text-foreground underline"
      >
        Sign in
      </Link>
    </>
  );

  if (pendingAccount) {
    return (
      <VerifyEmailStep
        account={pendingAccount}
        idPrefix="sign-up"
        description={`We sent a code to ${pendingAccount.email}. Enter it to finish signing up.`}
        footer={footer}
      />
    );
  }

  return (
    <AuthScreen
      title="Create an account"
      description="250 MB of space, files up to 100 MB each. No code, no waiting."
      footer={footer}
    >
      <form
        key="credentials"
        className="grid gap-5"
        onSubmit={credentials.onSubmit}
        aria-label="Sign up"
      >
        <FormField
          id="sign-up-email"
          label="Email"
          type="email"
          autoComplete="username"
          readOnly={credentials.pending}
        />
        <FormField
          id="sign-up-password"
          label="Password"
          type="password"
          autoComplete="new-password"
          minLength={8}
          readOnly={credentials.pending}
          hint="At least 8 characters"
        />
        {credentials.error && <Alert data-testid="sign-up-error">{credentials.error}</Alert>}
        <Button type="submit" size="lg" pending={credentials.pending} data-testid="sign-up-submit">
          {credentials.pending ? "Creating account…" : "Sign up"}
        </Button>
      </form>
    </AuthScreen>
  );
}
