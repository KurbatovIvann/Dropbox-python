import { Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { refreshSession, signIn, signUp, verifyEmail } from "@/lib/auth";

import { AuthCard } from "./AuthCard";
import { FormField } from "./FormField";
import { finishSignIn } from "./session";
import { field, secret, useSubmit } from "./use-submit";

interface Credentials {
  email: string;
  password: string;
}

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

  const verification = useSubmit(async (form) => {
    if (!pendingAccount) return;
    await verifyEmail(pendingAccount.email, field(form, "sign-up-code"));
    // Neon Auth signs in after verification by default; if it did not, sign in ourselves.
    if (!(await refreshSession())) await signIn(pendingAccount.email, pendingAccount.password);
    await enterApp();
  });

  const footer = (
    <>
      Already have an account?{" "}
      <Link to="/sign-in" className="font-medium text-foreground underline">
        Sign in
      </Link>
    </>
  );

  if (pendingAccount) {
    return (
      <AuthCard
        title="Check your email"
        description={`We sent a code to ${pendingAccount.email}. Enter it to finish signing up.`}
        footer={footer}
      >
        {/* `key` gives each step fresh inputs: React would otherwise reuse the email field. */}
        <form
          key="verify"
          className="grid gap-4"
          onSubmit={verification.onSubmit}
          aria-label="Verify email"
        >
          <FormField
            id="sign-up-code"
            label="Email code"
            inputMode="numeric"
            autoComplete="one-time-code"
          />
          {verification.error && <Alert data-testid="sign-up-error">{verification.error}</Alert>}
          <Button type="submit" disabled={verification.pending} data-testid="sign-up-verify">
            {verification.pending ? "Checking…" : "Verify and sign in"}
          </Button>
        </form>
      </AuthCard>
    );
  }

  return (
    <AuthCard
      title="Create an account"
      description="Sign-up is open to invited emails only."
      footer={footer}
    >
      <form
        key="credentials"
        className="grid gap-4"
        onSubmit={credentials.onSubmit}
        aria-label="Sign up"
      >
        <FormField id="sign-up-email" label="Email" type="email" autoComplete="email" />
        <FormField
          id="sign-up-password"
          label="Password"
          type="password"
          autoComplete="new-password"
          minLength={8}
        />
        {credentials.error && <Alert data-testid="sign-up-error">{credentials.error}</Alert>}
        <Button type="submit" disabled={credentials.pending} data-testid="sign-up-submit">
          {credentials.pending ? "Creating account…" : "Sign up"}
        </Button>
      </form>
    </AuthCard>
  );
}
