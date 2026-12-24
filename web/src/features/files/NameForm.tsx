import { useMutation } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { reasonOf } from "@/lib/api-error";

interface NameFormProps {
  /** The name to start from; it is selected up to `selectTo`. */
  initial?: string;
  selectTo?: number | undefined;
  action: string;
  save: (name: string) => Promise<unknown>;
  /** After a successful save, or when the person changed their mind. */
  onDone: () => void;
}

/** Asks for the name of a file or a folder, and shows why the server refused it. */
export function NameForm({ initial = "", selectTo, action, save, onDone }: NameFormProps) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const [name, setName] = useState(initial);
  const saving = useMutation({ mutationFn: () => save(name.trim()), onSuccess: onDone });

  // For a form that replaces something in an open dialog. A dialog that opens does it itself.
  useEffect(() => {
    input.current?.focus();
  }, []);

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (name.trim() === initial) onDone();
        else if (!saving.isPending) saving.mutate();
      }}
    >
      <Label htmlFor={id} className="mb-2">
        Name
      </Label>
      <Input
        id={id}
        data-testid="item-name"
        ref={input}
        autoComplete="off"
        required
        pattern=".*\S.*"
        title="At least one character"
        maxLength={255}
        readOnly={saving.isPending}
        value={name}
        aria-invalid={saving.isError}
        aria-describedby={saving.isError ? `${id}-error` : undefined}
        onFocus={(event) => {
          event.target.setSelectionRange(0, selectTo ?? initial.length);
        }}
        onChange={(event) => {
          setName(event.target.value);
          saving.reset();
        }}
      />
      {saving.isError && (
        <p id={`${id}-error`} role="alert" className="mt-2 text-sm text-destructive">
          {reasonOf(saving.error)}
        </p>
      )}
      <div className="mt-6 flex justify-end gap-2">
        <Button type="button" variant="outline" data-testid="name-cancel" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" data-testid="name-save" pending={saving.isPending}>
          {action}
        </Button>
      </div>
    </form>
  );
}
