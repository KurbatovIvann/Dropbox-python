import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  type ComponentProps,
  type ReactNode,
} from "react";

import { cn } from "@/lib/utils";

const CloseContext = createContext<() => void>(() => undefined);

/** For the content of a dialog: closes it and gives the focus back to where it was. */
export function useCloseDialog(): () => void {
  return useContext(CloseContext);
}

/** The browser's own <dialog>, open as a modal: it traps the focus and closes on Escape. */
export function Modal({ className, children, ...props }: ComponentProps<"dialog">) {
  const dialog = useRef<HTMLDialogElement>(null);
  const close = useCallback(() => {
    dialog.current?.close();
  }, []);

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialog}
      className={cn("border bg-card text-left text-card-foreground shadow-xl", className)}
      {...props}
    >
      <CloseContext value={close}>{children}</CloseContext>
    </dialog>
  );
}

interface DialogProps {
  title: string;
  onClose: () => void;
  children: ReactNode;
}

export function Dialog({ title, onClose, children }: DialogProps) {
  const titleId = useId();
  return (
    <Modal
      aria-labelledby={titleId}
      onClose={onClose}
      className="m-auto w-[calc(100%-2rem)] max-w-105 rounded-2xl p-6 backdrop:bg-black/50"
    >
      <h2 id={titleId} className="mb-5 font-display text-2xl font-semibold tracking-tight">
        {title}
      </h2>
      {children}
    </Modal>
  );
}
