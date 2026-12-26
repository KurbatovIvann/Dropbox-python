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
  /** Something is going on. Stays until its result takes its place. */
  isBusy?: boolean;
  action?: { label: string; run: () => Promise<void> };
}

/** Shows a notice in place of the one it came from, such as a result in place of "Moving…". */
export type ReplaceNotice = (next: NoticeContent) => void;

type Notify = (notice: NoticeContent) => ReplaceNotice;

const NotifyContext = createContext<Notify>(() => () => undefined);

/**
 * Shows one line at the bottom of the screen about what just happened. What the person may still
 * need, an action or the reason of a failure, stays next to it.
 */
export function useNotify() {
  return useContext(NotifyContext);
}

const SHOWN_FOR_MS = 10_000;
const MOST_SHOWN = 3;

/** `id` stays the same when a notice is replaced, `key` does not. */
type ShownNotice = NoticeContent & { id: number; key: number };

/** Only says that something is done, so the next notice may take its place. */
const isPlain = ({ isError, isBusy, action }: NoticeContent) => !isError && !isBusy && !action;

export function NoticeProvider({ children }: { children: ReactNode }) {
  // The oldest first.
  const [notices, setNotices] = useState<ShownNotice[]>([]);
  const lastKey = useRef(0);
  const notify = useCallback<Notify>((first) => {
    const id = ++lastKey.current;
    const show = (next: NoticeContent, key: number) => {
      setNotices((shown) =>
        [
          ...shown.filter((notice) => notice.id !== id && !isPlain(notice)),
          { ...next, id, key },
        ].slice(-MOST_SHOWN),
      );
    };
    show(first, id);
    return (next) => {
      show(next, ++lastKey.current);
    };
  }, []);
  const close = useCallback((key: number) => {
    setNotices((shown) => shown.filter((notice) => notice.key !== key));
  }, []);

  return (
    <NotifyContext value={notify}>
      {children}
      {/* Always there: a screen reader announces only what changes inside. Not atomic, or it would
          read the older notices again with each new one. */}
      <div
        role="status"
        aria-atomic="false"
        className="fixed inset-x-4 bottom-18 z-30 space-y-2 md:right-auto md:bottom-6 md:left-78 md:max-w-120"
      >
        {notices.map((notice) => (
          <NoticeLine key={notice.key} notice={notice} onClose={close} />
        ))}
      </div>
    </NotifyContext>
  );
}

function NoticeLine({ notice, onClose }: { notice: ShownNotice; onClose: (key: number) => void }) {
  const line = useRef<HTMLDivElement>(null);
  const [running, setRunning] = useState(false);
  const { action, key } = notice;
  // A failure waits until the person has seen it.
  const stays = running || notice.isError === true || notice.isBusy === true;

  useEffect(() => {
    if (stays) return;
    let timer = setTimeout(function leave() {
      // Not from under the pointer or the focus.
      if (line.current?.matches(":hover, :focus-within")) timer = setTimeout(leave, 1_000);
      else onClose(key);
    }, SHOWN_FOR_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [stays, onClose, key]);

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
        onClick={() => {
          onClose(key);
        }}
      >
        <CloseIcon />
      </Button>
    </div>
  );
}
