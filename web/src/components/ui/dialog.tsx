import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useRef,
  type ReactNode,
} from "react";

const CloseContext = createContext<() => void>(() => undefined);

/** For the content of a dialog: closes it and gives the focus back to where it was. */
export function useCloseDialog(): () => void {
  return useContext(CloseContext);
}

interface DialogProps {
  title: string;
  onClose: () => void;
  children: ReactNode;
}

/** A modal on the browser's own <dialog>: it traps the focus and closes on Escape. */
export function Dialog({ title, onClose, children }: DialogProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const close = useCallback(() => {
    dialog.current?.close();
  }, []);

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  return (
    <dialog
      ref={dialog}
      aria-labelledby={titleId}
      onClose={onClose}
      className="m-auto w-[calc(100%-2rem)] max-w-105 rounded-2xl border bg-card p-6 text-card-foreground shadow-xl backdrop:bg-black/50"
    >
      <h2 id={titleId} className="mb-5 font-display text-2xl font-semibold tracking-tight">
        {title}
      </h2>
      <CloseContext value={close}>{children}</CloseContext>
    </dialog>
  );
}
