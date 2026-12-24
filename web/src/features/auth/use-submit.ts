import { useMutation } from "@tanstack/react-query";
import type { SubmitEvent } from "react";

import { errorMessage } from "@/lib/auth-messages";

/** A form that sends once at a time and shows its error as a readable sentence. */
export function useSubmit(action: (form: FormData) => Promise<void>) {
  const { mutate, isPending, error, reset } = useMutation({
    mutationFn: action,
    // The form may hold a password: it leaves the memory together with the page.
    gcTime: 0,
  });

  function onSubmit(event: SubmitEvent<HTMLFormElement>): void {
    event.preventDefault();
    if (!isPending) mutate(new FormData(event.currentTarget));
  }

  return { onSubmit, pending: isPending, error: error && errorMessage(error), clearError: reset };
}

/** A text field, trimmed. Passwords use `secret`: spaces may be part of them. */
export function field(form: FormData, name: string): string {
  return secret(form, name).trim();
}

export function secret(form: FormData, name: string): string {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
}
