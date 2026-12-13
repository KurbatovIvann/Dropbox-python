import { Link, useNavigate } from "@tanstack/react-router";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { signIn } from "@/lib/auth";

import { AuthCard } from "./AuthCard";
import { FormField } from "./FormField";
import { finishSignIn } from "./session";
import { field, secret, useSubmit } from "./use-submit";

export function SignInPage() {
  const navigate = useNavigate();
  const { pending, error, onSubmit } = useSubmit(async (form) => {
    await signIn(field(form, "sign-in-email"), secret(form, "sign-in-password"));
    await finishSignIn();
    await navigate({ to: "/" });
  });

  return (
    <AuthCard
      title="Sign in"
      description="Use the email you were invited with."
      footer={
        <>
          No account yet?{" "}
          <Link to="/sign-up" className="font-medium text-foreground underline">
            Sign up
          </Link>
        </>
      }
    >
      <form className="grid gap-4" onSubmit={onSubmit} aria-label="Sign in">
        <FormField id="sign-in-email" label="Email" type="email" autoComplete="email" />
        <FormField
          id="sign-in-password"
          label="Password"
          type="password"
          autoComplete="current-password"
        />
        {error && <Alert data-testid="sign-in-error">{error}</Alert>}
        <Button type="submit" disabled={pending} data-testid="sign-in-submit">
          {pending ? "Signing in…" : "Sign in"}
        </Button>
      </form>
    </AuthCard>
  );
}
