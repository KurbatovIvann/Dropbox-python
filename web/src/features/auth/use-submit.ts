import { useState, type SubmitEvent } from "react";

import { errorMessage } from "@/lib/auth-messages";

/** Form submit state: one request at a time, the error as a readable sentence. */
export function useSubmit(action: (form: FormData) => Promise<void>) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(form: FormData): Promise<void> {
    setPending(true);
    setError(null);
    try {
      await action(form);
    } catch (caught) {
      setError(errorMessage(caught));
    } finally {
      setPending(false);
    }
  }

  function onSubmit(event: SubmitEvent<HTMLFormElement>): void {
    event.preventDefault();
    if (pending) return;
    void run(new FormData(event.currentTarget));
  }

  return {
    pending,
    error,
    onSubmit,
    clearError: () => {
      setError(null);
    },
  };
}

/** A text field, trimmed. Passwords use `secret`: spaces may be part of them. */
export function field(form: FormData, name: string): string {
  return secret(form, name).trim();
}

export function secret(form: FormData, name: string): string {
  const value = form.get(name);
  return typeof value === "string" ? value : "";
}
