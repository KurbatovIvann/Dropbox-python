import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { CloseIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";

export interface NoticeContent {
  text: string;
  isError?: boolean;
  /** Something is going on. Stays until the next notice says how it ended. */
  isBusy?: boolean;
  action?: { label: string; run: () => Promise<void> };
}

const NotifyContext = createContext<(notice: NoticeContent) => void>(() => undefined);

/** Shows one line at the bottom of the screen about what just happened, in place of the last one. */
export function useNotify() {
  return useContext(NotifyContext);
}

const SHOWN_FOR_MS = 10_000;

export function NoticeProvider({ children }: { children: ReactNode }) {
  const [notice, setNotice] = useState<(NoticeContent & { key: number }) | null>(null);
  const notify = useCallback((next: NoticeContent) => {
    setNotice((last) => ({ ...next, key: (last?.key ?? 0) + 1 }));
  }, []);
  const close = useCallback(() => {
    setNotice(null);
  }, []);

  return (
    <NotifyContext value={notify}>
      {children}
      {/* Always there: a screen reader announces only what changes inside. */}
      <div
        role="status"
        className="fixed inset-x-4 bottom-18 z-30 md:right-auto md:bottom-6 md:left-78 md:max-w-120"
      >
        {notice && <NoticeLine key={notice.key} notice={notice} onClose={close} />}
      </div>
    </NotifyContext>
  );
}

function NoticeLine({ notice, onClose }: { notice: NoticeContent; onClose: () => void }) {
  const line = useRef<HTMLDivElement>(null);
  const [running, setRunning] = useState(false);
  // A failure waits until the person has seen it.
  const stays = running || notice.isError === true || notice.isBusy === true;

  useEffect(() => {
    if (stays) return;
    let timer = setTimeout(function leave() {
      // Not from under the pointer or the focus.
      if (line.current?.matches(":hover, :focus-within")) timer = setTimeout(leave, 1_000);
      else onClose();
    }, SHOWN_FOR_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [stays, onClose]);

  const { action } = notice;
  return (
    <div
      ref={line}
      data-testid="notice"
      className="flex items-center gap-1 rounded-xl bg-foreground py-1.5 pr-1.5 pl-4 text-background shadow-xl"
    >
      {notice.isBusy && <Spinner className="mr-2 shrink-0" />}
      <p className="line-clamp-3 min-w-0 flex-1 py-1.5 wrap-anywhere">{notice.text}</p>
      {action && (
        <Button
          variant="ghost"
          className="underline underline-offset-4"
          data-testid="notice-action"
          pending={running}
          onClick={() => {
            setRunning(true);
            void action.run();
          }}
        >
          {action.label}
        </Button>
      )}
      <Button
        variant="ghost"
        size="icon"
        aria-label="Close message"
        data-testid="notice-close"
        onClick={onClose}
      >
        <CloseIcon />
      </Button>
    </div>
  );
}
